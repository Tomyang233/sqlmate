"""数据集快照标识（阶段 7.1）。

全量评测与云端演示跑在不同的数据库快照上：演示库按规则裁剪（geolocation 去重、
限制订单时间范围），必须能被识别出来，避免把裁剪库上的结果当成 dev / test 结论。

演示库由 ``scripts/build_demo_db.py`` 导入完成后写入单行 ``demo_snapshot`` 表；
本模块只做一次只读元数据探测，不执行任何模型 / gold SQL，也不把 ``demo_snapshot``
放进沙箱表白名单（模型生成的 SQL 仍然访问不到它）。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from sqlmate.execution.pool import get_pool

DEMO_SNAPSHOT_TABLE = "demo_snapshot"


class SnapshotProbeError(RuntimeError):
    """探测失败（连接不可用、权限不足等）；调用方决定降级方式。"""


@dataclass(frozen=True)
class SnapshotInfo:
    demo: bool
    snapshot_id: str | None = None
    rules: dict[str, Any] | None = None
    row_counts: dict[str, Any] | None = None
    source_manifest_sha256: str | None = None
    created_at: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "demo": self.demo,
            "snapshot_id": self.snapshot_id,
            "rules": self.rules,
            "row_counts": self.row_counts,
            "source_manifest_sha256": self.source_manifest_sha256,
            "created_at": self.created_at,
            "error": self.error,
        }


@lru_cache(maxsize=8)
def _probe(dsn: str) -> SnapshotInfo:
    try:
        with get_pool(dsn).connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass(%s) IS NOT NULL", (DEMO_SNAPSHOT_TABLE,))
                exists = cur.fetchone()
                if not exists or not exists[0]:
                    return SnapshotInfo(demo=False)
                cur.execute(
                    "SELECT snapshot_id, rules, row_counts, "
                    "source_manifest_sha256, created_at::text "
                    f"FROM {DEMO_SNAPSHOT_TABLE} LIMIT 1"
                )
                row = cur.fetchone()
    except Exception as exc:  # 连接 / 权限 / 表结构异常统一转探测失败
        raise SnapshotProbeError(str(exc).strip()) from exc

    if row is None:
        return SnapshotInfo(demo=False)
    return SnapshotInfo(
        demo=True,
        snapshot_id=str(row[0]),
        rules=_as_dict(row[1]),
        row_counts=_as_dict(row[2]),
        source_manifest_sha256=str(row[3]) if row[3] is not None else None,
        created_at=str(row[4]) if row[4] is not None else None,
    )


def probe_snapshot(dsn: str) -> SnapshotInfo:
    """探测目标库是否为演示裁剪快照；结果按 DSN 缓存。"""
    return _probe(dsn)


def clear_snapshot_cache() -> None:
    """清空探测缓存（测试或换库后调用）。"""
    _probe.cache_clear()


def _as_dict(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None
