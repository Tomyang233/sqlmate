"""切片噪声带与信号判定（评测协议，见 docs/experiment_protocol.md）。

把“看结果”退化成一次对照：每个切片 n 条配对样本对应一个噪声带，变化落在
噪声带内就判为噪声、不进归因会。两个前提缺一不可：
1. 切片内 n 足够大（n < MIN_SIGNAL_N 标记样本不足，不判信号）；
2. 比较的是同一批题的配对结果（由 compare_runs 校验样本 ID 集合一致）。

锚点：dev 全量约 155 条时，1 条 ≈ 0.65pp，3 条以内 ≈ 2pp 视为噪声。
推广：任意切片 n 的噪声带 = NOISE_SAMPLES / n × 100 pp。
"""

from __future__ import annotations

NOISE_SAMPLES = 3  # 少于等于这么多条的波动视为噪声
MIN_SIGNAL_N = 10  # 切片样本数低于此值，噪声带过宽，标记“样本不足”不判信号

# 全量 dev 上 <2pp 的提升不开归因会（与 3/155≈1.94pp 对齐，作为最小显著阈值）
MIN_SIGNAL_PP_FULL = 2.0


def noise_band_pp(n: int) -> float:
    """切片 n 条样本的配对噪声带（单位 pp）。n<=0 返回极大值（视为不可判）。"""
    if n <= 0:
        return 1000.0
    return round(NOISE_SAMPLES * 100 / n, 2)


def classify_signal(delta_pp: float, n: int) -> str:
    """判定配对变化是否为信号。

    返回 ``"signal"`` / ``"noise"`` / ``"underpowered"``。
    ``underpowered`` 表示切片样本太少，噪声带过宽，不应据此下结论。
    """
    if n < MIN_SIGNAL_N:
        return "underpowered"
    if abs(delta_pp) >= noise_band_pp(n):
        return "signal"
    return "noise"


def signal_label(verdict: str) -> str:
    """human-readable 标签，供报告渲染。"""
    return {
        "signal": "信号",
        "noise": "噪声",
        "underpowered": "样本不足",
    }.get(verdict, verdict)
