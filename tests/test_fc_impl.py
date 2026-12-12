"""design/impl 接入：fc_digest 模板 + fc_whale_history 台账 + Engine 钩子。"""
import sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src/ui"))
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import dashboard_server as ds  # noqa: E402
from fc_digest import format_alert, format_hourly, format_whale_change  # noqa: E402
from fc_whale_history import WhaleHistory  # noqa: E402


def test_format_hourly_sections_and_omissions():
    txt = format_hourly({
        "time": "12月12日 16:00",
        "assets": [{"name": "比特币", "price": 47491.0, "day_pct": 2.6, "hour_pct": 0.4,
                    "hour_from": 47300.0, "levels": ["上方 48,000（差 1.1%）"]}],
        "analysis": "今天整体在涨。",
        "situation": "盘面平稳。",
        "outlook": {"hour": "偏向看多，把握不大", "long": "方向看不准，只能当参考", "advice": "轻仓观望，别追单"},
        "whales": [{"name": "巨鲸4号", "positions": []},
                   {"name": "巨鲸1号", "summary": "持仓做空", "pnl": 25390000.0, "pnl_prev": 24800000.0,
                    "positions": [1], "action": "加仓了以太坊空单"}]})
    assert "🌲 森林时钟 · 12月12日 16:00" in txt
    assert "【价格】" in txt and "今天 +2.6%" in txt and "上个小时 +0.4%" in txt
    assert "【现在什么情况】" in txt and "【接下来怎么看】" in txt
    assert "【巨鲸在做什么】" in txt and "巨鲸4号 没有持仓" in txt
    assert "【我的仓位】" not in txt and "【关注的股票】" not in txt  # 无内容整块省略


def test_format_whale_change_close_with_pnl():
    txt = format_whale_change({
        "whale": "巨鲸3号", "kind": "close", "coin": "比特币", "side": "short",
        "qty": 280.8, "notional": 13090000, "entry_px": 47322.0, "entry_time": "12月12日 08:06",
        "exit_px": 47491.0, "realized_pnl": -47000.0, "estimated": True,
        "now": "还持有：以太坊做空单等 23 条仓位"})
    assert "🐋 巨鲸3号 · 平仓" in txt
    assert "币种：比特币做空" in txt
    assert "开仓价：47,322.00 美元（12月12日 08:06 开仓）" in txt
    assert "平仓价：47,491.00 美元" in txt
    assert "这笔收益：约亏 5 万美元（预估）" in txt


def test_format_alert_kinds():
    assert format_alert("chain", "大额转账", ["甲转出 1 个比特币"]).startswith("🔗 大额转账")
    assert format_alert("system", "数据出问题了", ["巨鲸数据没更新"]).startswith("🔧 数据出问题了")


def test_whale_history_roundtrip(tmp_path):
    h = WhaleHistory(str(tmp_path / "wh.db"))
    ts = 1700000000
    h.join("0xA", "巨鲸甲", 10000, ts=ts)
    h.record_event("0xA", "open", "BTC", "long", 1.5, 47000, ts=ts + 10)
    h.record_event("0xA", "close", "BTC", "long", 1.5, 48000, estimated=False,
                   realized_pnl=1500.0, ts=ts + 3600)
    h.record_event("0xA", "close", "ETH", "short", 2, 1500, estimated=True,
                   realized_pnl=-500.0, ts=ts + 7200)
    h.snapshot("0xA", 200000, 3000, 50000, ts=ts + 7200)
    s = h.summary("0xA")
    assert s["realized"] == 1000.0 and s["floating"] == 3000 and s["total_pnl"] == 4000.0
    assert s["closes"] == 2 and s["win_rate"] == 0.5
    assert s["best"][0] == "BTC" and s["worst"][0] == "ETH"
    lines = h.first_page_lines("巨鲸甲", "0xA")
    assert lines[0] == "巨鲸甲" and any("加入后总盈亏" in x for x in lines) and "查看历史 ›" in lines
    h.leave("0xA", ts=ts + 8000)
    row = h.db.execute("SELECT left_at FROM whale_profile WHERE address='0xA'").fetchone()
    assert row[0] == ts + 8000
    h.join("0xA", "巨鲸甲", 20000, ts=ts + 9000)  # 重新关注接续档案
    row = h.db.execute("SELECT joined_at, left_at, threshold FROM whale_profile WHERE address='0xA'").fetchone()
    assert row[1] is None and row[2] == 20000 and row[0] == ts  # joined_at 不变（首次加入）


def _stub_wallet():
    class W:
        def __init__(self, snap):
            self._snap = snap

        def get_snapshot(self):
            return self._snap
    return W


def test_engine_records_whale_event_into_ledger(tmp_path):
    eng = ds.Engine.__new__(ds.Engine)
    eng.dir = str(tmp_path)
    eng.watchlist = None
    ev = {"kind": "平仓", "coin": "BTC", "side": "-", "label": "巨鲸甲",
          "address": "0xA", "szi": 0.0, "prev_szi": -0.5, "delta_szi": 0.5,
          "entry_px": 48000.0, "prev_entry_px": 47000.0, "close_px": 48000.0,
          "pnl_est": 500.0, "pnl_basis": "fills_close", "delta_usd": 24000.0,
          "upnl": 0.0, "ts": 1700000000}
    eng._hist_record_event(ev, "0xA")
    hist = eng._whale_history()
    row = hist.db.execute("SELECT kind, coin, side, realized_pnl, estimated FROM whale_event WHERE address='0xA'").fetchone()
    assert row == ("close", "BTC", "short", 500.0, 0)


def test_engine_fc_whale_text_close(tmp_path):
    eng = ds.Engine.__new__(ds.Engine)
    eng.dir = str(tmp_path)
    W = _stub_wallet()
    w = W({"ok": True, "positions": [{"coin": "ETH", "side": "空", "notional": 9000, "open_avg_px": 1500}]})
    ev = {"kind": "平仓", "coin": "BTC", "side": "-", "label": "巨鲸甲",
          "address": "0xA", "szi": 0.0, "prev_szi": -0.5, "delta_szi": 0.5,
          "entry_px": 48000.0, "prev_entry_px": 47000.0, "close_px": 48000.0,
          "pnl_est": -500.0, "pnl_basis": "mark_px", "delta_usd": 24000.0, "ts": 1700000000}
    txt = eng._fc_whale_text(ev, w)
    assert txt is not None
    assert "🐋 巨鲸甲 · 平仓" in txt
    assert "开仓价：47,000.00 美元" in txt and "平仓价：48,000.00 美元" in txt
    assert "这笔收益：约亏 500 美元（预估）" in txt
    assert "它现在：还持有：以太坊做空单共 1 条仓位" in txt


def test_backfill_creates_profiles(tmp_path):
    eng = ds.Engine.__new__(ds.Engine)
    eng.dir = str(tmp_path)

    class WL:
        def list(self):
            return [{"address": "0xB", "label": "巨鲸乙", "move_threshold_usd": 5000, "joined_at": 1690000000}]

        def get(self, a):
            W = _stub_wallet()
            return W({"ok": True, "account_value": 100000, "margin_used": 1000,
                      "positions": [{"upnl": 123.0}]})

    eng.watchlist = WL()
    eng._whale_hist_backfill()
    hist = eng._whale_history()
    row = hist.db.execute("SELECT label, joined_at, threshold FROM whale_profile WHERE address='0xB'").fetchone()
    assert row == ("巨鲸乙", 1690000000, 5000)
    snap = hist.db.execute("SELECT account_value, floating_pnl FROM whale_snapshot WHERE address='0xB'").fetchone()
    assert snap == (100000, 123.0)


def test_qty_and_coin_humanized_no_scientific():
    txt = format_whale_change({
        "whale": "巨鲸3号", "kind": "open", "coin": "xyz:SPCX", "side": "short",
        "qty": 62020.0, "notional": 8637776.0, "entry_px": 139.28, "entry_time": "12月12日 16:43",
        "floating_pnl": -12000.0, "now": "还持有：SPCX（xyz 市场）做空 62,020 个"})
    assert "币种：SPCX（xyz 市场）做空" in txt
    assert "数量：62,020 个" in txt and "e+" not in txt and "E+" not in txt
    txt2 = format_whale_change({
        "whale": "巨鲸3号", "kind": "add", "coin": "BTC", "side": "long",
        "qty": 280.829, "notional": 13000000.0, "entry_px": 47000.0,
        "add_count": 3, "total_qty": 62020.0, "avg_px": 46500.0, "floating_pnl": 100.0})
    assert "数量：280.829 个" in txt2
    assert "累计 62,020 个" in txt2 and "e+" not in txt2


def test_fc_whale_text_now_consistent_when_snapshot_empty(tmp_path):
    """快照暂缺/事件无 address 时，开仓汇报现状必须与事件仓位自洽，不得写已无持仓。"""
    eng = ds.Engine.__new__(ds.Engine)
    eng.dir = str(tmp_path)
    W = _stub_wallet()
    class WL:
        def list(self):
            return [{"address": "0xABC", "label": "巨鲸3号"}]

        def get(self, a):
            return W({"ok": True, "positions": []}) if a == "0xABC" else None
    eng.watchlist = WL()
    ev = {"kind": "新开仓", "coin": "xyz:SPCX", "side": "空", "label": "巨鲸3号",
          "szi": -62020.0, "prev_szi": 0.0, "delta_szi": -62020.0,
          "entry_px": 139.28, "prev_entry_px": None, "close_px": None,
          "pnl_est": None, "pnl_basis": None, "delta_usd": 8637776.0, "ts": 1700000000}
    w, addr = eng._whale_for_event(ev)
    assert addr == "0xABC" and w is not None  # 无 address 字段时按标签回退解析
    txt = eng._fc_whale_text(ev, w)
    assert "🐋 巨鲸3号 · 开仓" in txt
    assert "币种：SPCX（xyz 市场）做空" in txt
    assert "数量：62,020 个" in txt
    assert "已无持仓" not in txt
    assert "它现在：还持有：SPCX（xyz 市场）做空 62,020 个" in txt


def test_whale_detect_retains_prev_during_one_tick_gap():
    """仓位暂缺一轮后恢复同仓位：不得误报新开仓；连续两轮缺失才确认平仓；事件带 address。"""
    from ui.whale import HyperliquidWhale
    w = HyperliquidWhale(address="0xABC", label="巨鲸3号")
    pos = {"coin": "xyz:SPCX", "szi": -62020.0, "side": "空", "entry_px": 139.28,
           "open_avg_px": 139.28, "upnl": -100.0, "mark_px": 139.3, "leverage": 5,
           "liq_px": None, "notional": 8637776.0}
    w._prev_positions = {"xyz:SPCX": {"szi": -62020.0, "entry_px": 139.28, "open_avg_px": 139.28,
                                      "upnl": -100.0, "mark_px": 139.3, "leverage": 5, "side": "空"}}
    w._primed = True
    w.snapshot = {"ok": True, "positions": [], "ts": 0}
    events = []
    w._on_event = events.append
    w._fetch_fills = lambda: []
    w._fetch_marks = lambda: {}
    w._fetch_state = lambda: {"ok": True, "account_value": 1000, "margin_used": 0,
                              "xyz_account_value": 0, "positions": [dict(pos)], "ts": 0}
    w._tick()
    assert events == [] and "xyz:SPCX" in w._prev_positions
    w._fetch_state = lambda: {"ok": True, "account_value": 1000, "margin_used": 0,
                              "xyz_account_value": 0, "positions": [], "ts": 0}
    w._tick()  # 缺失第 1 轮：不报平仓，且 _prev 保留该仓位
    assert events == [] and "xyz:SPCX" in w._prev_positions
    w._fetch_state = lambda: {"ok": True, "account_value": 1000, "margin_used": 0,
                              "xyz_account_value": 0, "positions": [dict(pos)], "ts": 0}
    w._tick()  # 恢复同仓位：不得误报新开仓
    assert events == [], events
    w._fetch_state = lambda: {"ok": True, "account_value": 1000, "margin_used": 0,
                              "xyz_account_value": 0, "positions": [], "ts": 0}
    w._tick()
    w._tick()  # 连续两轮缺失 → 确认平仓一次
    assert [e["kind"] for e in events] == ["平仓"]
    assert events[0].get("address") == "0xABC"
