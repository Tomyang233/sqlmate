"""方向判断用的快速小切片选择（两层评测，见 docs/experiment_protocol.md）。

全量 dev 跑一次成本不低；在确认方向前，先在固定的 ~40 条分层小切片上快跑，
方向对了再上全量。切片按 category 分层、seed 固定，保证两次快跑选中同一批题，
从而可配对比较（compare_runs 会校验样本 ID 集合一致）。
"""

from __future__ import annotations

import random
from typing import Sequence

from .dataset import EvalSample

FAST_SLICE_DEFAULT_SIZE = 40
FAST_SLICE_SEED = 42


def select_fast_slice(
    samples: Sequence[EvalSample],
    size: int = FAST_SLICE_DEFAULT_SIZE,
    seed: int = FAST_SLICE_SEED,
) -> list[EvalSample]:
    """从样本中按 category 分层、确定性地选出 size 条。

    - size >= 总样本数：原样返回（不截断）；
    - 分层配额按各类别占比四舍五入分配，余数循环补齐/扣减；
    - 同 seed 同输入必返回同批 ID（可复现、可配对）；
    - 返回顺序与原数据集一致，便于阅读。
    """
    if size <= 0:
        raise ValueError("fast 切片 size 必须 > 0")
    total = len(samples)
    if total == 0:
        return []
    if size >= total:
        return list(samples)

    rng = random.Random(seed)
    strata: dict[str, list[EvalSample]] = {}
    for sample in samples:
        strata.setdefault(sample.category or "unassigned", []).append(sample)

    quotas = {
        category: round(len(items) * size / total) for category, items in strata.items()
    }
    # 四舍五入可能让总数偏离 size，按类别顺序循环修正
    diff = size - sum(quotas.values())
    categories = sorted(strata)
    guard = 0
    while diff != 0 and categories and guard < len(categories) * 1000:
        guard += 1
        category = categories[(guard - 1) % len(categories)]
        if diff > 0 and quotas[category] < len(strata[category]):
            quotas[category] += 1
            diff -= 1
        elif diff < 0 and quotas[category] > 0:
            quotas[category] -= 1
            diff += 1

    selected: list[EvalSample] = []
    for category in categories:
        items = list(strata[category])
        rng.shuffle(items)
        selected.extend(items[: quotas[category]])

    order = {sample.id: index for index, sample in enumerate(samples)}
    selected.sort(key=lambda sample: order[sample.id])
    return selected
