"""巨鲸监控器的 per-instance 门槛与摘要限量测试（巨鲸3号 NMTD 高频多资产场景）。"""
from __future__ import annotations

from ui.whale import HyperliquidWhale


def _pos(coin, szi, entry, notional=None, upnl=0.0):
    return {
        "coin": coin,
        "szi": szi,
        "side": "多" if szi > 0 else "空",
        "entry_px": entry,
        "leverage": 5,
        "leverage_type": "cross",
        "upnl": upnl,
        "liq_px": None,
        "notional": abs(szi) * entry if notional is None else notional,
    }


def test_per_instance_move_threshold():
    w = HyperliquidWhale(address="0x0", label="巨鲸3号", move_threshold_usd=250_000.0)
    w._prev_positions = {"ETH": -10_000.0}
    # 增量 100 ETH × $1400 = $140,000 < $250,000 → 不报
    assert w._detect_change([_pos("ETH", -10_100.0, 1400.0)]) == []
    # 增量 200 ETH × $1400 = $280,000 ≥ 门槛 → 报加仓
    events = w._detect_change([_pos("ETH", -10_200.0, 1400.0)])
    assert len(events) == 1
    assert events[0]["kind"] == "加仓"
    assert events[0]["label"] ==  "巨鲸3号"


def test_default_threshold_unaffected():
    w = HyperliquidWhale(address="0x0", label="巨鲸默认")
    assert w.move_threshold_usd == 10_000.0
    w._prev_positions = {"BTC": 0.0}
    events = w._detect_change([_pos("BTC", 1.0, 50_000.0)])
    assert len(events) == 1 and events[0]["kind"] == "新开仓"


def test_digest_lists_all_positions_uniformly():
    """待遇一致：巨鲸3号整点摘要列全部仓位，不截断（旧 digest_limit 行为已移除）。"""
    w = HyperliquidWhale(address="0x0", label="巨鲸3号")
    assert not hasattr(w, "digest_limit")
    w.snapshot = {
        "ok": True,
        "positions": [
            _pos("AAA", 1, 100.0, notional=100.0),
            _pos("ETH", -19106.4239, 1413.15, notional=27_744_438.0),
            _pos("BTC", -66.2269, 47325.9, notional=3_113_393.0),
            _pos("HYPE", 317068.68, 61.9702, notional=18_941_366.0),
        ],
        "ts": 0,
    }
    text = w.format_digest(zh=True)
    for coin in ("AAA", "ETH", "BTC", "HYPE"):
        assert coin in text, coin
    assert "仅列前" not in text


def test_whale3_threshold_defaults_differ_from_1_2():
    """巨鲸3号 $250k，巨鲸1/2号默认 $10k——门槛不同、待遇一致。"""
    w3 = HyperliquidWhale(address="0x0", label="巨鲸3号", move_threshold_usd=250_000.0)
    w1 = HyperliquidWhale(address="0x0", label="巨鲸1号")
    assert w3.move_threshold_usd == 250_000.0
    assert w1.move_threshold_usd == 10_000.0
