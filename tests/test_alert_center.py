"""阶段 4 子项 2：告警中心门控（ack/snooze/重要性绕过）+ /api/alerts 接口。"""
from __future__ import annotations

import collections
import json
import threading
import time
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import ui.dashboard_server as ds
from ui.dashboard_server import DB, Engine, Handler, JsonStore


class _Notify:
    def __init__(self):
        self.sent = []
        self.enabled = True
        self.weixin_target = ""
        self.email_ok = True

    def send(self, text, **kw):
        self.sent.append(text)

    def _email_allowed_now(self, *a, **k):
        return True


def _engine(tmp_path):
    e = Engine.__new__(Engine)
    e.db = DB(tmp_path / "history.db")
    e.alert_controls_store = JsonStore(tmp_path / "alert_controls.json", {})
    e.notify = _Notify()
    e.pbuf = {}
    e.last_alert = {}
    e.last_dip = {}
    e.last_round = {}
    e.prev_price = {}
    return e


def _fast(e, sym="BTCUSDT", price=101.5, base_price=100.0):
    """默认 +1.5%：过 BTC 阈值 1% 但低于重要事件线 2%，走普通门控路径。"""
    base = time.time() - ds.ALERT_WINDOW - 5
    e.pbuf[sym] = collections.deque([(base, base_price)])
    e._fast_alert(sym, price)


def _events(e):
    return e.db.all("SELECT * FROM alert_events ORDER BY id")


def test_snooze_suppresses_push_but_still_records(tmp_path):
    e = _engine(tmp_path)
    _fast(e)
    assert len(e.notify.sent) == 1
    e.alert_snooze("fast_move", "BTCUSDT:+1", 1, minutes=60)
    e.last_alert.clear()  # 绕过原 1h 冷却，单测门控层
    _fast(e, price=101.6)
    assert len(e.notify.sent) == 1, "静默期内不应再推送"
    ev = _events(e)
    assert "suppressed:snooze" in ev[-1]["channels"] and "importance:normal" in ev[-1]["channels"]
    # 到期（改写 snooze_until 到过去）恢复推送
    data = e._controls_get()
    ck = e._alert_center_key("fast_move", "BTCUSDT:+1", 1)
    data[ck]["snooze_until"] = int((time.time() - 1) * 1000)
    e._controls_set(data)
    e.last_alert.clear()
    _fast(e, price=101.7)
    assert len(e.notify.sent) == 2


def test_ack_window_and_direction_isolation(tmp_path):
    e = _engine(tmp_path)
    e.alert_ack("fast_move", "BTCUSDT:+1", 1)
    e.last_alert.clear()
    _fast(e)  # +1 被 ack 抑制
    assert e.notify.sent == []
    _fast(e, price=98.5)  # -1 方向隔离（-1.5% 非重要事件）：正常推送
    assert len(e.notify.sent) == 1
    # ack 过窗：把 ack_ts 改到窗外后恢复
    data = e._controls_get()
    ck = e._alert_center_key("fast_move", "BTCUSDT:+1", 1)
    data[ck]["ack_ts"] = int((time.time() - ds.ALERT_ACK_WINDOW_SEC - 10) * 1000)
    e._controls_set(data)
    e.last_alert.clear()
    _fast(e, price=101.8)
    assert len(e.notify.sent) == 2
    # clear 清除控制
    e.alert_clear("fast_move", "BTCUSDT:+1", 1)
    assert e._alert_center_key("fast_move", "BTCUSDT:+1", 1) not in e._controls_get()


def test_critical_bypasses_snooze_and_ack(tmp_path):
    e = _engine(tmp_path)
    e.alert_snooze("fast_move", "BTCUSDT:+1", 1, minutes=600)
    e.alert_ack("fast_move", "BTCUSDT:+1", 1)
    # +25% ≥ 2×阈值(1%) → critical，绕过双抑制
    _fast(e, price=125.0)
    assert len(e.notify.sent) == 1
    ev = _events(e)
    assert "importance:critical" in ev[-1]["channels"] and "suppressed" not in ev[-1]["channels"]


def test_critical_bypasses_cooldown(tmp_path):
    """冷却内出现重要事件（≥2 倍阈值）不再被吞：立即推送并刷新冷却基线。"""
    e = _engine(tmp_path)
    _fast(e)  # 普通 +1.5% 首推
    assert len(e.notify.sent) == 1
    _fast(e, price=103.0)  # 冷却内但 +3% ≥ 2×1% → 重要事件绕过冷却
    assert len(e.notify.sent) == 2
    _fast(e, price=103.5)  # 本簇重要推送后 1h 内不再重复（防刷屏）
    assert len(e.notify.sent) == 2
    rows = _events(e)
    assert "importance:critical" in rows[-1]["channels"]


def test_whale_gate_and_critical_bypass(tmp_path):
    e = _engine(tmp_path)
    emails = []
    e._send_email = lambda text, subject="": emails.append(subject)
    e.watchlist = SimpleNamespace(get=lambda a: SimpleNamespace(notify_tg=True, notify_email=True))
    ev_small = {"ts": int(time.time()), "kind": "新开仓", "coin": "BTC", "side": "多",
                "label": "1号", "address": "0xabc", "prev_szi": 0.0, "szi": 1.0,
                "delta_usd": 1000.0, "entry_px": 50000.0}
    e.alert_snooze("whale", "1号:新开仓:BTC", 1, minutes=60)
    e._on_whale_event(ev_small)
    assert e.notify.sent == [] and emails == []
    rows = _events(e)
    assert "suppressed:snooze" in rows[-1]["channels"]
    # 大额变动 critical：绕过静默照常推送
    e._on_whale_event({**ev_small, "delta_usd": 500_000.0})
    assert len(e.notify.sent) == 1 and len(emails) == 1
    rows = _events(e)
    assert "importance:critical" in rows[-1]["channels"]


def test_alerts_recent_annotations(tmp_path):
    e = _engine(tmp_path)
    _fast(e)
    e.alert_ack("fast_move", "BTCUSDT:+1", 1)
    rows = e.alerts_recent(10)
    assert rows[0]["importance"] == "normal" and rows[0]["suppressed"] is False
    assert rows[0]["acked"] is True and rows[0]["snoozed"] is False
    e.alert_snooze("fast_move", "BTCUSDT:+1", 1, minutes=30)
    rows = e.alerts_recent(10, atype="fast_move")
    assert rows[0]["snoozed"] is True
    assert e.alerts_recent(10, atype="news") == []


def test_controls_persist_to_json_file(tmp_path):
    store = JsonStore(tmp_path / "alert_controls.json", {})
    e = _engine(tmp_path)
    e.alert_controls_store = store
    e.alert_snooze("dip", "ETHUSDT", -1, minutes=45)
    reopened = JsonStore(tmp_path / "alert_controls.json", {})
    assert reopened.get() == store.get()
    ck = Engine._alert_center_key("dip", "ETHUSDT", -1)
    assert ck in reopened.get()


def test_alerts_http_api_ack_snooze_list(tmp_path):
    e = _engine(tmp_path)
    _fast(e)
    old_engine = getattr(Handler, "engine", None)
    old_access = getattr(Handler, "access", None)
    Handler.engine = e
    Handler.access = ds.Access(set())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h = {"Host": f"127.0.0.1:{port}"}
        st, _, b = ds._http(port, "GET", "/api/alerts?limit=5", h)
        assert st == 200 and json.loads(b)["events"][0]["type"] == "fast_move"
        js = {"Content-Type": "application/json", **h}
        st, _, b = ds._http(port, "POST", "/api/alerts/ack", js,
                            json.dumps({"type": "fast_move", "key": "BTCUSDT:+1", "direction": 1}).encode())
        assert st == 200 and json.loads(b)["ok"] is True
        st, _, b = ds._http(port, "POST", "/api/alerts/snooze", js,
                            json.dumps({"type": "badtype", "key": "x"}).encode())
        assert st == 400
        st, _, b = ds._http(port, "GET", "/api/alerts", h)
        assert json.loads(b)["events"][0]["acked"] is True
    finally:
        srv.shutdown()
        if old_engine is None:
            try:
                del Handler.engine
            except AttributeError:
                pass
        else:
            Handler.engine = old_engine
        if old_access is None:
            try:
                del Handler.access
            except AttributeError:
                pass
        else:
            Handler.access = old_access
