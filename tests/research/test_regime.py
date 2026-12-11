"""跨市场环境验证（原则 4）单元测试：状态判定 PIT 安全、分段、稳定性判断。"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from research.data_access import OhlcvBar
from research.regime import (
    REGIMES,
    RegimeConfig,
    classify_regime_at,
    segment_bars_by_regime,
)


def _bars(closes, start=None):
    start = start or datetime(2026, 1, 1, tzinfo=timezone.utc)
    out = []
    for i, c in enumerate(closes):
        t = start + timedelta(minutes=i)
        out.append(OhlcvBar(event_time=t, available_at=t, open=c, high=c, low=c, close=c, volume=1.0))
    return out


def test_insufficient_data_returns_none():
    bars = _bars([100, 101, 102])
    cfg = RegimeConfig(vol_window_bars=60, trend_window_bars=240)
    assert classify_regime_at(bars, 2, cfg) is None


def test_pit_safety_future_bars_do_not_change_past_classification():
    """在第 i 根之后的 K 线无论怎么变，都不应影响第 i 根的判定（只看 bars[:i+1]）。"""
    base = [100 + math.sin(i / 5) for i in range(400)]
    bars_a = _bars(base)
    # 追加极端未来数据
    bars_b = bars_a + _bars([1000, 1, 1000, 1], start=bars_a[-1].event_time + timedelta(minutes=1))
    cfg = RegimeConfig(vol_window_bars=30, trend_window_bars=120)
    i = 350
    assert classify_regime_at(bars_a, i, cfg) == classify_regime_at(bars_b[: i + 1], i, cfg)


def test_trending_series_classified_as_trend():
    # 单边上涨 → 效率比高 → 趋势类
    closes = [100 * (1.001 ** i) for i in range(400)]
    bars = _bars(closes)
    cfg = RegimeConfig(vol_window_bars=30, trend_window_bars=120, efficiency_threshold=0.3)
    reg = classify_regime_at(bars, 350, cfg)
    assert reg in ("trend_high_vol", "trend_low_vol")


def test_oscillating_series_classified_as_range():
    # 来回拉锯 → 效率比低 → 震荡类
    closes = [100 + 5 * (1 if i % 2 == 0 else -1) for i in range(400)]
    bars = _bars(closes)
    cfg = RegimeConfig(vol_window_bars=30, trend_window_bars=120, efficiency_threshold=0.3)
    reg = classify_regime_at(bars, 350, cfg)
    assert reg in ("range_high_vol", "range_low_vol")


def test_segment_groups_sum_le_total():
    closes = [100 + math.sin(i / 7) * 10 + i * 0.01 for i in range(500)]
    bars = _bars(closes)
    groups = segment_bars_by_regime(bars)
    total = sum(len(v) for v in groups.values())
    # 前 240 根因趋势窗口不足被判 None 丢弃，其后全部归类
    assert total <= len(bars)
    assert total > 0
    assert set(groups) == set(REGIMES)
