"""阶段 6 子项 1：告警级反馈核心（合成数据，不依赖网络/真实库）。"""
from __future__ import annotations

METHOD = "alert_level_feedback"


def _series_up():
    # 每分钟 +1 的线性价：t0=0 起 100,101,...
    base = 1_700_000_100_000
    return [(base + i * 60_000, 100.0 + i) for i in range(2000)]


def _ev(id_, ts, type_, direction, symbol="BTCUSDT", price=None, channels="attempted_resend_direct"):
    return {"id": id_, "ts": ts, "type": type_, "key": f"k{id_}", "direction": direction,
            "symbol": symbol, "price": price, "channels": channels}


def test_hit_rate_and_suppressed_excluded():
    from research.alert_level_feedback import evaluate_alert_events
    series = _series_up()
    t0 = series[0][0]
    events = ([_ev(i, t0, "fast_move", 1) for i in range(10)]            # 上涨中做多方向 → 全命中
              + [_ev(100 + i, t0, "fast_move", -1) for i in range(10)]   # 反方向 → 全未命中
              + [_ev(200, t0, "fast_move", 1, channels="importance:normal;suppressed:ack")]  # 抑制不进统计
              + [_ev(300, t0, "chain", None, symbol="ETH")]              # 无方向 → 排除
              + [_ev(301, t0, "news", 1, symbol="BTC/ETH")]              # 多标签 → 排除
              + [_ev(302, t0, "whale", -1, symbol="xyz:XYZ100")])        # 无序列 → 排除
    r = evaluate_alert_events(events, {"BTCUSDT": series}, horizons_min=(15,))
    cell = [c for c in r["cells"] if c["alert_type"] == "fast_move"][0]
    assert cell["n"] == 20 and cell["hits"] == 10 and cell["hit_rate"] == 0.5
    assert r["counts_by_type"]["fast_move"] == {"total": 21, "pushed": 20, "suppressed": 1}
    excl = r["excluded_pushed_events_first_horizon"]
    assert excl.get("no_direction") == 1 and excl.get("news_multi") == 1 and excl.get("no_series") == 1
    assert cell["insufficient_sample"] is True  # n=20 < 30


def test_binomial_significance_all_hits():
    from research.alert_level_feedback import evaluate_alert_events
    series = _series_up()
    t0 = series[0][0]
    events = [_ev(i, t0, "fast_move", 1) for i in range(40)]
    r = evaluate_alert_events(events, {"BTCUSDT": series}, horizons_min=(15,))
    cell = r["cells"][0]
    assert cell["hit_rate"] == 1.0 and cell["significant_05"] is True
    assert cell["p_binom_two_sided"] < 0.001
    assert cell["mean_signed_ret"] > 0


def test_map_symbol():
    from research.alert_level_feedback import map_symbol
    assert map_symbol("BTCUSDT") == ("BTCUSDT", "binance")
    assert map_symbol("ETH") == ("ETHUSDT", "short_alias")
    assert map_symbol("xyz:XYZ100") == ("xyz:XYZ100", "hl_xyz")
    assert map_symbol("BTC/ETH") == (None, "news_multi")
    assert map_symbol("ETH") [0] == "ETHUSDT"
    assert map_symbol("USDC") == ("USDCUSDT", "short_alias")  # 短名一律补 USDT，取数失败计 no_series
    assert map_symbol(None) == (None, "empty")
