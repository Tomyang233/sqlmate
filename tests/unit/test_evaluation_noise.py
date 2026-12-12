"""噪声带与信号判定（docs/experiment_protocol.md §2）。"""

from __future__ import annotations

import math

from sqlmate.evaluation.adjudication import noise


def test_noise_band_pp_anchored_to_three_samples():
    # 锚点：dev 全量约 155 条，1 条 ≈ 0.65pp，3 条 ≈ 1.94pp。
    assert noise.noise_band_pp(155) == 1.94
    assert math.isclose(noise.noise_band_pp(40), 7.5)
    assert noise.noise_band_pp(10) == 30.0
    assert noise.noise_band_pp(1) == 300.0


def test_noise_band_pp_nonpositive_is_unsignalable():
    # n<=0 视为不可判，给一个远大于任何可能变化的值。
    assert noise.noise_band_pp(0) == 1000.0
    assert noise.noise_band_pp(-5) == 1000.0


def test_classify_signal_underpowered_when_slice_small():
    # 切片样本不足（n < MIN_SIGNAL_N）时，无论变化多大都不判信号。
    assert noise.classify_signal(delta_pp=100.0, n=5) == "underpowered"
    assert noise.classify_signal(delta_pp=-100.0, n=9) == "underpowered"


def test_classify_signal_boundary_is_inclusive():
    # |Δ| 恰好等于噪声带：判为信号（>= 取等）。
    assert noise.classify_signal(delta_pp=30.0, n=10) == "signal"  # 带 = 30.0
    # 略低于带：噪声。
    assert noise.classify_signal(delta_pp=29.9, n=10) == "noise"


def test_classify_signal_full_dev_two_percent_rule():
    # 全量 dev（n≈155）上：+2pp 判信号（2.0 >= 1.94），+1.9pp 判噪声。
    assert noise.classify_signal(delta_pp=2.0, n=155) == "signal"
    assert noise.classify_signal(delta_pp=1.9, n=155) == "noise"
    # 负向变化也用绝对值判定。
    assert noise.classify_signal(delta_pp=-2.5, n=155) == "signal"


def test_signal_label_maps_to_chinese():
    assert noise.signal_label("signal") == "信号"
    assert noise.signal_label("noise") == "噪声"
    assert noise.signal_label("underpowered") == "样本不足"
    # 未知值原样回传，避免渲染崩溃。
    assert noise.signal_label("weird") == "weird"
