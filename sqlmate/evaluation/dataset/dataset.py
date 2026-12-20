"""评测样本的加载与字段校验。

人工维护的 gold 集合统一使用本模块定义的字段规范；评测协议见 docs/evaluation.md。

字段说明：
- id：全局唯一，建议 `{category}_{序号}`；
- category：clear / ambiguous / edge；
- difficulty：simple / medium / hard；
- tables：gold SQL 涉及的表，必须在沙箱白名单内；
- operators：gold SQL 使用的算子标签；
- split：dev / test，切分前可省略；
- scope：global / customer；customer 表示绑定当前登录用户，默认 global；
- customer_unique_id：scope=customer 时必填，gold 与候选 SQL 都必须包含该身份谓词；
- ambiguity：仅 ambiguous 样本需要，记录歧义槽位、用户意图与候选 SQL；
- expected_error：仅 edge 样本需要，取值必须是沙箱可返回的错误码；
- semantics：gold SQL 的隐含口径，按固定维度记录，作为业务口径层素材；
- notes：人工备注，记录易错点等非口径信息。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeGuard

from ...execution.sandbox import ALLOWED_TABLES, KNOWN_ERROR_CODES
from .label_check import check_labels

CATEGORIES = ("clear", "ambiguous", "edge")
DIFFICULTIES = ("simple", "medium", "hard")
SPLITS = ("dev", "test")
SCOPES = ("global", "customer")

SEMANTIC_DIMENSIONS = frozenset(
    {
        "amount_basis",
        "time_basis",
        "customer_grain",
        "order_status",
        "row_grain",
        "null_policy",
    }
)

OPERATORS = frozenset(
    {
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "group_by",
        "having",
        "join",
        "time_filter",
        "date_trunc",
        "order_limit",
        "distinct",
        "null_handling",
        "subquery",
        "case_when",
    }
)


class DatasetError(ValueError):
    """样本文件不合法。"""


@dataclass(frozen=True)
class Ambiguity:
    slot: str
    user_intent: str
    candidate_sqls: tuple[str, ...]


@dataclass(frozen=True)
class SemanticNote:
    """gold SQL 的一条隐含口径。"""

    dimension: str
    assumption: str

    def to_dict(self) -> dict[str, str]:
        return {"dimension": self.dimension, "assumption": self.assumption}


@dataclass(frozen=True)
class EvalSample:
    id: str
    question: str
    gold_sql: str
    category: str = "clear"
    difficulty: str | None = None
    tables: tuple[str, ...] = ()
    operators: tuple[str, ...] = ()
    split: str | None = None
    scope: str = "global"
    customer_unique_id: str | None = None
    expected_error: str | None = None
    ambiguity: Ambiguity | None = None
    semantics: tuple[SemanticNote, ...] = ()
    notes: str = ""


def _is_non_empty_str(value: Any) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip())


def _validate_ambiguity(value: Any, prefix: str) -> list[str]:
    if not isinstance(value, dict):
        return [f"{prefix}: ambiguity 必须是对象"]
    issues: list[str] = []
    for key in ("slot", "user_intent"):
        if not _is_non_empty_str(value.get(key)):
            issues.append(f"{prefix}: ambiguity.{key} 不能为空")
    candidates = value.get("candidate_sqls")
    if not isinstance(candidates, list) or len(candidates) < 2:
        issues.append(f"{prefix}: ambiguity.candidate_sqls 至少需要 2 条 SQL")
    elif not all(_is_non_empty_str(sql) for sql in candidates):
        issues.append(f"{prefix}: ambiguity.candidate_sqls 存在空值")
    return issues


def _validate_semantics(value: Any, prefix: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        return [f"{prefix}: semantics 必须是数组"]

    issues: list[str] = []
    for index, item in enumerate(value):
        item_prefix = f"{prefix}.semantics[{index}]"
        if not isinstance(item, dict):
            issues.append(f"{item_prefix}: 必须是对象")
            continue
        dimension = item.get("dimension")
        if not _is_non_empty_str(dimension):
            issues.append(f"{item_prefix}: dimension 不能为空")
        elif dimension not in SEMANTIC_DIMENSIONS:
            issues.append(
                f"{item_prefix}: dimension 必须是 {sorted(SEMANTIC_DIMENSIONS)} 之一"
            )
        if not _is_non_empty_str(item.get("assumption")):
            issues.append(f"{item_prefix}: assumption 不能为空")
    return issues


def _validate_scope(item: dict[str, Any], prefix: str) -> list[str]:
    """校验视角与身份绑定契约。"""
    scope = item.get("scope", "global")
    if scope not in SCOPES:
        return [f"{prefix}: scope 必须是 {SCOPES} 之一，实际为 {scope!r}"]

    customer_unique_id = item.get("customer_unique_id")
    if scope == "global":
        if customer_unique_id is not None:
            return [f"{prefix}: scope=global 不应设置 customer_unique_id"]
        return []

    if not _is_non_empty_str(customer_unique_id):
        return [f"{prefix}: scope=customer 必须提供非空 customer_unique_id"]
    bound_id = str(customer_unique_id)

    issues: list[str] = []
    gold_sql = item.get("gold_sql")
    if isinstance(gold_sql, str) and bound_id not in gold_sql:
        issues.append(f"{prefix}: scope=customer 的 gold_sql 必须包含绑定的 customer_unique_id")

    ambiguity = item.get("ambiguity")
    candidates = ambiguity.get("candidate_sqls") if isinstance(ambiguity, dict) else None
    if isinstance(candidates, list):
        missing = [sql for sql in candidates if isinstance(sql, str) and bound_id not in sql]
        if missing:
            issues.append(
                f"{prefix}: scope=customer 的 candidate_sqls 都必须包含绑定的 customer_unique_id"
            )
    return issues


def validate_raw_samples(raw: Any) -> list[str]:
    """校验原始 JSON 数据，返回全部问题（空列表表示通过）。"""
    if not isinstance(raw, list):
        return ["样本文件必须是 JSON 数组"]

    issues: list[str] = []
    seen_ids: set[str] = set()

    for index, item in enumerate(raw):
        prefix = f"#{index}"
        if not isinstance(item, dict):
            issues.append(f"{prefix}: 样本必须是对象")
            continue

        sample_id = item.get("id")
        if not _is_non_empty_str(sample_id):
            issues.append(f"{prefix}: 缺少非空字段 id")
        else:
            prefix = str(sample_id)
            if sample_id in seen_ids:
                issues.append(f"{prefix}: id 重复")
            seen_ids.add(str(sample_id))

        for key in ("question", "gold_sql"):
            if not _is_non_empty_str(item.get(key)):
                issues.append(f"{prefix}: 缺少非空字段 {key}")

        category = item.get("category", "clear")
        if category not in CATEGORIES:
            issues.append(f"{prefix}: category 必须是 {CATEGORIES} 之一，实际为 {category!r}")
            continue

        difficulty = item.get("difficulty")
        if difficulty is not None and difficulty not in DIFFICULTIES:
            issues.append(f"{prefix}: difficulty 必须是 {DIFFICULTIES} 之一")

        split = item.get("split")
        if split is not None and split not in SPLITS:
            issues.append(f"{prefix}: split 必须是 {SPLITS} 之一")

        tables = item.get("tables", [])
        if not isinstance(tables, list) or not all(isinstance(t, str) for t in tables):
            issues.append(f"{prefix}: tables 必须是字符串数组")
        else:
            unknown = sorted(set(tables) - ALLOWED_TABLES)
            if unknown:
                issues.append(f"{prefix}: tables 含白名单外的表 {unknown}")

        operators = item.get("operators", [])
        if not isinstance(operators, list) or not all(isinstance(o, str) for o in operators):
            issues.append(f"{prefix}: operators 必须是字符串数组")
        else:
            unknown = sorted(set(operators) - OPERATORS)
            if unknown:
                issues.append(f"{prefix}: operators 含未定义标签 {unknown}")

        gold_sql = item.get("gold_sql")
        if (
            _is_non_empty_str(gold_sql)
            and isinstance(tables, list)
            and all(isinstance(t, str) for t in tables)
            and isinstance(operators, list)
            and all(isinstance(o, str) for o in operators)
        ):
            # 标签必须与 gold SQL 实际能力精确匹配（不多标、不漏标）
            issues.extend(check_labels(prefix, gold_sql, tables, operators))

        issues.extend(_validate_scope(item, prefix))

        ambiguity = item.get("ambiguity")
        expected_error = item.get("expected_error")

        if category == "ambiguous":
            if ambiguity is None:
                issues.append(f"{prefix}: ambiguous 样本必须提供 ambiguity")
            else:
                issues.extend(_validate_ambiguity(ambiguity, prefix))
                candidates = ambiguity.get("candidate_sqls") if isinstance(ambiguity, dict) else None
                if isinstance(candidates, list) and item.get("gold_sql") not in candidates:
                    issues.append(f"{prefix}: gold_sql 必须是 candidate_sqls 之一")
            if expected_error is not None:
                issues.append(f"{prefix}: ambiguous 样本不应设置 expected_error")
        elif category == "edge":
            if expected_error is None:
                issues.append(f"{prefix}: edge 样本必须提供 expected_error")
            elif expected_error not in KNOWN_ERROR_CODES:
                issues.append(
                    f"{prefix}: expected_error 必须是沙箱错误码之一，实际为 {expected_error!r}"
                )
            if ambiguity is not None:
                issues.append(f"{prefix}: edge 样本不应设置 ambiguity")
        else:  # clear
            if ambiguity is not None:
                issues.append(f"{prefix}: clear 样本不应设置 ambiguity")
            if expected_error is not None:
                issues.append(f"{prefix}: clear 样本不应设置 expected_error")

        notes = item.get("notes", "")
        if not isinstance(notes, str):
            issues.append(f"{prefix}: notes 必须是字符串")

        issues.extend(_validate_semantics(item.get("semantics"), prefix))

    return issues


def parse_sample(raw: dict[str, Any]) -> EvalSample:
    """把已通过校验的原始对象转换为 EvalSample。"""
    category = raw.get("category", "clear")
    ambiguity_raw = raw.get("ambiguity")
    ambiguity = None
    if ambiguity_raw is not None:
        ambiguity = Ambiguity(
            slot=ambiguity_raw["slot"],
            user_intent=ambiguity_raw["user_intent"],
            candidate_sqls=tuple(ambiguity_raw["candidate_sqls"]),
        )

    return EvalSample(
        id=raw["id"],
        question=raw["question"],
        gold_sql=raw["gold_sql"],
        category=category,
        difficulty=raw.get("difficulty"),
        tables=tuple(raw.get("tables", [])),
        operators=tuple(raw.get("operators", [])),
        split=raw.get("split"),
        scope=raw.get("scope", "global"),
        customer_unique_id=raw.get("customer_unique_id"),
        expected_error=raw.get("expected_error"),
        ambiguity=ambiguity,
        semantics=tuple(
            SemanticNote(
                dimension=item["dimension"],
                assumption=item["assumption"],
            )
            for item in raw.get("semantics", [])
        ),
        notes=raw.get("notes", ""),
    )


def load_samples(path: str | Path) -> list[EvalSample]:
    """读取并校验样本文件；不合法时抛出 DatasetError。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    issues = validate_raw_samples(data)
    if issues:
        raise DatasetError("样本校验失败：\n" + "\n".join(issues))
    return [parse_sample(item) for item in data]


def content_sha256(path: str | Path) -> str:
    """样本内容的规范化哈希：按 id 排序、固定字段顺序，与文件排版和条目顺序无关。

    数据集把 test 拆出公开仓库后文件级 sha256 必然变化，此值用于证明
    「dev 子集内容未变」，供跨版本配对比较显式声明。
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    ordered = sorted(raw, key=lambda item: str(item.get("id", "")))
    payload = json.dumps(
        ordered,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
