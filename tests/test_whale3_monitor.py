"""巨鲸监控器的 per-instance 门槛与摘要限量测试（巨鲸3号 NMTD 高频多资产场景）。"""
from __future__ import annotations

import ui.whale as whale_mod
from ui.whale import HyperliquidWhale


def test_whale_label_normalization():
    """标签统一编号：尾部括号后缀去掉，推送与看板一致；无后缀不变。"""
    assert whale_mod._normalize_whale_label("巨鲸3号(NMTD)") == "巨鲸3号"
    assert whale_mod._normalize_whale_label("巨鲸1号") == "巨鲸1号"
    assert whale_mod._normalize_whale_label("自定义 (test) ") == "自定义"
    w = HyperliquidWhale(address="0x0", label="巨鲸3号(NMTD)")
    assert w.label == "巨鲸3号"
    w2 = HyperliquidWhale.from_config({"address": "0x0", "label": "巨鲸2号(abc)"})
    assert w2.label == "巨鲸2号"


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
    assert w._detect_change([_pos("ETH", -10_100.0, 1400.0)], []) == []
    # 增量 200 ETH × $1400 = $280,000 ≥ 门槛 → 报加仓
    events = w._detect_change([_pos("ETH", -10_200.0, 1400.0)], [])
    assert len(events) == 1
    assert events[0]["kind"] == "加仓"
    assert events[0]["label"] ==  "巨鲸3号"


def test_default_threshold_unaffected():
    w = HyperliquidWhale(address="0x0", label="巨鲸默认")
    assert w.move_threshold_usd == 10_000.0
    w._prev_positions = {"BTC": 0.0}
    events = w._detect_change([_pos("BTC", 1.0, 50_000.0)], [])
    assert len(events) == 1 and events[0]["kind"] == "新开仓"


def test_digest_lists_all_positions_uniformly():
    """待遇一致：≤5 条时巨鲸3号整点摘要列全部仓位（BTC/ETH 优先排序在子项内单独验证）。"""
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


def test_digest_caps_five_prioritizing_btc_eth():
    """整点汇报每地址最多 5 条：BTC/ETH 优先（即使名义最小），其余按名义降序，截断行标注条数。"""
    w = HyperliquidWhale(address="0x0", label="巨鲸X")
    w.snapshot = {"ok": True, "ts": 0, "positions": [
        _pos("EEE", 1, 10.0, notional=60.0),
        _pos("ETH", -1, 10.0, notional=2.0),
        _pos("AAA", 1, 10.0, notional=100.0),
        _pos("DDD", 1, 10.0, notional=70.0),
        _pos("BTC", 1, 10.0, notional=1.0),
        _pos("CCC", 1, 10.0, notional=80.0),
        _pos("BBB", 1, 10.0, notional=90.0),
    ]}
    text = w.format_digest(zh=True)
    assert text.index("BTC") < text.index("ETH") < text.index("AAA")
    for coin in ("AAA", "BBB", "CCC"):
        assert coin in text, coin
    assert "DDD" not in text and "EEE" not in text
    assert "另有 2 条仓位未列示" in text
    assert text.count("• ") == 6  # 5 条仓位 + 1 行截断说明


def test_whale3_threshold_defaults_differ_from_1_2():
    """巨鲸3号 $250k，巨鲸1/2号默认 $10k——门槛不同、待遇一致。"""
    w3 = HyperliquidWhale(address="0x0", label="巨鲸3号", move_threshold_usd=250_000.0)
    w1 = HyperliquidWhale(address="0x0", label="巨鲸1号")
    assert w3.move_threshold_usd == 250_000.0
    assert w1.move_threshold_usd == 10_000.0


def test_平仓事件从_fills_取成交价而非_0():
    """平仓/方向反转时，entry_px 应从同币种最近的反向成交取均价，避免 0.0。"""
    w = HyperliquidWhale(address="0x0", label="测试", move_threshold_usd=10_000.0)
    # 先持仓 BTC 多 1.0 @ 50000
    w._prev_positions = {"BTC": 1.0}
    # 全平仓：szi 为 0，side 保留原来的“多”
    positions = [{"coin": "BTC", "szi": 0.0, "side": "多", "entry_px": 50000.0,
                  "leverage": 5, "leverage_type": "cross", "upnl": 0.0, "liq_px": None,
                  "notional": 0.0}]
    fills = [
        {"coin": "BTC", "dir": "Open Short", "px": 51000.0, "sz": "1.0", "time": 1000},
        {"coin": "BTC", "dir": "Open Short", "px": 52000.0, "sz": "1.0", "time": 1000},
    ]
    events = w._detect_change(positions, fills)
    assert len(events) == 1, events
    e = events[0]
    assert e["kind"] == "平仓", e
    # 反向成交均价 = (51000*1 + 52000*1)/2 = 51500
    assert abs(e["entry_px"] - 51500.0) < 1e-6, e
    assert abs(e["delta_usd"] - 51500.0) < 1e-6, e
    assert e["entry_px"] != 0.0 and e["delta_usd"] != 0.0, e

    # 取不到反向成交时，回退到开仓价
    w._prev_positions = {"ETH": 4.0}
    events2 = w._detect_change([{"coin": "ETH", "szi": 0.0, "side": "多", "entry_px": 3000.0,
                                 "leverage": 5, "leverage_type": "cross", "upnl": 0.0,
                                 "liq_px": None, "notional": 0.0}], [])
    assert len(events2) == 1, events2
    assert events2[0]["entry_px"] == 3000.0, events2
    assert events2[0]["delta_usd"] == abs(0.0 - 4.0) * 3000.0, events2
