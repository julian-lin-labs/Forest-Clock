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
    assert "当前持仓：以太坊做空单共 1 条仓位" in txt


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
    assert "当前持仓：SPCX（xyz 市场）做空 62,020 个" in txt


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


def test_format_hourly_v4_template():
    from fc_digest import format_hourly_v4
    txt = format_hourly_v4({
        "date": "12月12日 18:00", "btc": 47491.0, "eth": 1460.0,
        "analysis": "今天整体在涨，短线偏强。", "notices": ["过去 1 小时有急涨急跌。"],
        "outlook_1h": "偏向看多，把握不大（过去十次大约对5次，跟抛硬币差不多）",
        "outlook_15d": "方向看不准，只能当参考", "advice": "轻仓观望，别追单",
        "whales": [{"label": "巨鲸4号", "positions": "", "floating": 0, "prev_floating": None, "action": None},
                   {"label": "巨鲸1号", "positions": "持仓做空", "floating": -630000.0,
                    "prev_floating": -600000.0, "action": "加仓了以太坊空单"}],
        "stocks_up": "NVDA +2.5%", "stocks_down": "COKE -3.0%"})
    assert "比特币 47,491 美元" in txt and "以太坊 1,460 美元" in txt
    assert "【近期通知】" in txt and "【接下来怎么看】" in txt and "【巨鲸在做什么】" in txt
    assert "巨鲸4号 没有持仓" in txt
    assert "浮亏 63 万美元（上个小时 60 万，浮亏扩大 3 万）" in txt  # 第九版 impl 新措辞（浮盈增加/浮亏扩大）
    assert "涨幅：NVDA +2.5% · 降幅：COKE -3.0%" in txt
    assert "【我的仓位】" not in txt and "【现在什么情况】" not in txt


def test_digest_uses_v4_when_btc_eth_present(tmp_path):
    import threading
    from types import SimpleNamespace
    e = ds.Engine.__new__(ds.Engine)
    e.lock = threading.RLock()
    e.dir = str(tmp_path)
    e.prices = {"BTCUSDT": {"price": 47491.0, "chg_pct": 2.6},
                "ETHUSDT": {"price": 1460.0, "chg_pct": 1.8}}
    e.pred = {"BTC_short": {"dir": 1, "calib_hit": 0.5}, "ETH_short": {"dir": 1}, "BTC_long": {"dir": 0}, "ETH_long": {"dir": 0}}
    e.hist5 = {}
    e.stock_q = {"NVDA": {"chg_pct": 2.5}, "COKE": {"chg_pct": -3.0}, "AAPL": {"chg_pct": 0.4}}
    e.watchlist = SimpleNamespace(
        list=lambda: [{"address": "0xA", "label": "巨鲸4号"}],
        get=lambda a: SimpleNamespace(get_snapshot=lambda: {"ok": True, "account_value": 1000, "positions": []}))
    out = e.digest()
    assert "比特币 47,491 美元" in out and "以太坊 1,460 美元" in out
    assert "【接下来怎么看】" in out and "建议：轻仓观望，别追单" in out
    assert "巨鲸4号 没有持仓" in out
    assert "涨幅：NVDA +2.5% · 降幅：COKE -3.0%" in out and "AAPL" not in out
    assert "【我的仓位】" not in out and "【现在什么情况】" not in out


def test_weekly_report_formatter():
    from fc_digest import format_weekly_report
    txt = format_weekly_report({"week_label": "12月7日–12月13日", "pred_n": 140, "pred_hit": 68,
                                "whales": [("巨鲸3号", 420000.0), ("巨鲸1号", -310000.0)]})
    assert "上周预测对了 68 次，错了 72 次（已结算 140 次）" in txt
    assert "1. 巨鲸3号 赚 42 万美元" in txt and "2. 巨鲸1号 亏 31 万美元" in txt


def test_calibration_last100_scoreboard(tmp_path):
    e = ds.Engine.__new__(ds.Engine)
    e.db = ds.DB(tmp_path / "history.db")
    for i in range(120):  # 最近100应只计最新100条（按 matures 倒序）
        e.db.run("INSERT INTO predictions(k,src,resolved,p,y,hit,cover,matures) VALUES('BTC_short','live',1,0.6,?, ?,1,?)",
                 (1 if i < 20 else 0, 1 if i < 20 else 0, 1700000000000 + i * 60000))
    st = e.calibration_status()
    assert st["last100"] == {"n": 100, "hit": 0}  # 最新100条全是后20轮起的未命中段前100



def test_weekly_report_text_and_dedup(tmp_path):
    e = ds.Engine.__new__(ds.Engine)
    e.dir = str(tmp_path)
    e.db = ds.DB(tmp_path / "history.db")
    now = 1700000000  # 周二 2023-11-14 22:13 UTC；周报窗口=[周一-7d, 周一)
    lt = time.localtime(now)
    monday = int((now - (lt.tm_wday * 86400 + lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec)) // 86400 * 86400)
    for i in range(10):
        e.db.run("INSERT INTO predictions(k,src,resolved,p,y,hit,cover,matures) VALUES('BTC_short','live',1,0.6,?,?,1,?)",
                 (1 if i < 7 else 0, 1 if i < 7 else 0, monday * 1000 - 86400000 + i * 3600000))
    txt = e._weekly_report_text(now)
    assert txt is not None and "上周预测对了 7 次，错了 3 次（已结算 10 次）" in txt
    assert e._weekly_report_text(now) is None  # 同周不重复发送


def test_notify_cfg_and_whale_enabled_and_chain_toggle(tmp_path):
    import json
    from fc_digest import format_weekly_report  # noqa: F401  (双份同步回归锚)
    import notifier
    path = tmp_path / "notify_settings.json"
    path.write_text(json.dumps({"tg": False, "dnd_start": "21:00", "dnd_end": "08:00"}), encoding="utf-8")
    cfg = notifier.load_notify_cfg(path)
    assert cfg["tg"] is False and cfg["email"] is True and cfg["dnd_start"] == "21:00"
    n = notifier.Notifier(); n.settings_path = str(path)
    _orig_quiet = n._in_quiet_hours
    n._in_quiet_hours = lambda now=None: False  # 与时钟无关地验邮件开关
    assert n._email_allowed_now() is True  # 邮件开关开、非静默
    path.write_text(json.dumps({"email": False, "dnd_start": "21:00", "dnd_end": "08:00"}), encoding="utf-8")
    n._cfg_cache = (0.0, dict(notifier.NOTIFY_CFG_DEFAULTS))
    assert n._email_allowed_now() is False  # 邮件关即停
    n._in_quiet_hours = _orig_quiet
    import datetime as _dt
    assert n._in_quiet_hours(_dt.datetime(2026, 1, 1, 22, 0)) is True  # 静默时段字符串生效
    assert n._in_quiet_hours(_dt.datetime(2026, 1, 1, 12, 0)) is False
    # 巨鲸 enabled 持久化往返
    from whale import HyperliquidWhale
    w = HyperliquidWhale("0x" + "7" * 40, "测试鲸", enabled=False)
    assert w.to_config()["enabled"] is False
    w2 = HyperliquidWhale.from_config(w.to_config())
    assert w2.enabled is False
    assert w2._tick() == (True, None)  # 暂停时不采集
