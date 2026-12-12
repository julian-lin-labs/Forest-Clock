"""阶段 7 验收补：通知设置接真实后端（开关落盘且生效）。"""
from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import ui.dashboard_server as ds
from ui.dashboard_server import DB, Engine


class _Notify:
    def __init__(self):
        self.sent = []
        self.enabled = True
        self.weixin_target = ""
        self.email_ok = True

    def send(self, text, **kw):
        self.sent.append((text, kw))

    def _email_allowed_now(self, *a, **k):
        return True

    def status(self):
        return {}


def _engine(tmp_path):
    e = Engine.__new__(Engine)
    e.lock = threading.RLock()
    e.db = DB(tmp_path / "history.db")
    e.dir = tmp_path
    e.notify = _Notify()
    e.emails = []
    e._send_email = lambda text, subject="": e.emails.append(subject)
    e.watchlist = type("WL", (), {
        "list": lambda self: [{"address": "0xabc", "label": "巨鲸1号", "notify_tg": True,
                               "notify_email": False, "digest": True}],
        "get": lambda self, a: SimpleNamespace(notify_tg=True, notify_email=True),
    })()
    return e


def _post(port, path, obj):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("POST", path, json.dumps(obj), {"Content-Type": "application/json", "Host": f"127.0.0.1:{port}"})
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r.status, json.loads(body or b"{}")


def _serve(tmp_path, eng):
    old_engine = getattr(ds.Handler, "engine", None)
    old_access = getattr(ds.Handler, "access", None)
    ds.Handler.engine = eng
    ds.Handler.access = ds.Access(set())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ds.Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port, old_engine, old_access


def test_settings_endpoints_and_effect(tmp_path):
    e = _engine(tmp_path)
    srv, port, oe, oa = _serve(tmp_path, e)
    try:
        st, _, b = ds._http(port, "GET", "/api/settings", {"Host": f"127.0.0.1:{port}"})
        assert st == 200
        s = json.loads(b)
        assert s["alert_types"]["fast_move"] is True and s["whales"][0]["label"] == "巨鲸1号"
        st, j = _post(port, "/api/settings/alert-type", {"type": "fast_move", "enabled": False})
        assert st == 200 and j["alert_types"]["fast_move"] is False
        saved = json.loads((tmp_path / "alert_type_switches.json").read_text())
        assert saved == {"fast_move": False}  # 真落盘
        # 生效：关掉后 _alert_push 只落盘不发送
        e._alert_push("fast_move", "BTCUSDT:1", 1, "急涨", symbol="BTCUSDT", price=100.0)
        assert e.notify.sent == []
        ev = e.db.all("SELECT channels FROM alert_events")
        assert "suppressed:disabled_by_config" in ev[-1]["channels"]
        # 打开恢复
        st, j = _post(port, "/api/settings/alert-type", {"type": "fast_move", "enabled": True})
        assert j["alert_types"]["fast_move"] is True
        st, j = _post(port, "/api/settings/alert-type", {"type": "bogus", "enabled": True})
        assert st == 400
    finally:
        srv.shutdown(); ds.Handler.engine = oe; ds.Handler.access = oa


def test_whale_notify_off_sends_nothing(tmp_path):
    e = _engine(tmp_path)
    e.watchlist = type("WL", (), {"get": lambda self, a: SimpleNamespace(notify_tg=False, notify_email=False)})()
    e._on_whale_event({"kind": "开仓", "coin": "BTC", "side": "多", "label": "巨鲸1号",
                       "address": "0xabc", "szi": 1.0, "prev_szi": 0.0, "delta_szi": 1.0,
                       "entry_px": 50000.0, "delta_usd": 50000.0, "ts": 1700000000})
    assert e.notify.sent == [] and e.emails == []


def test_page_wires_settings_defs():
    page = ds.PAGE
    assert "/api/settings/alert-type" in page and "SETTINGS_DEFS" in page
    assert "FCUI.init" in page and 'id="pageMenu"' in page and 'id="globalMenu"' in page
    assert 'id="refresh"' not in page and "cPhase" not in page
    # 原型第二版：巨鲸横排胶囊 + 持仓卡片 + 预测人话 + 菜单扩容
    assert 'id="whaleChips"' in page and 'id="wposCards"' in page
    assert "fc-m-whale" in page and "fc-m-status" in page and "每只巨鲸单独设置" in page
    assert "过去十次大约对" in page and "查看详情" in page and "whale:" in page


def _get(port, path):
    st, _, b = ds._http(port, "GET", path, {"Host": f"127.0.0.1:{port}"})
    return st, json.loads(b or b"{}")


class _ChainStub:
    def __init__(self):
        self.eth_addrs = {}
        self.btc_addrs = {}
        self._lock = threading.RLock()

    def recent(self, n=50):
        return []

    def pnl_summary(self):
        return []


def test_snooze_all_global_suppression(tmp_path):
    e = _engine(tmp_path)
    from ui.dashboard_server import JsonStore
    e.alert_controls_store = JsonStore(tmp_path / "alert_controls.json", {})
    e.alert_snooze("__all__", "__all__", None, 60)
    assert e._alert_suppression("fast_move", "BTC", 1) == "snooze"
    assert e._alert_suppression("fast_move", "BTC", 1, critical=True) is None  # 重要事件绕过
    e.alert_clear("__all__", "__all__", None)
    assert e._alert_suppression("fast_move", "BTC", 1) is None


def test_settings_debug_endpoints(tmp_path):
    e = _engine(tmp_path)
    e.chain = _ChainStub()
    srv, port, oe, oa = _serve(tmp_path, e)
    try:
        st, j = _post(port, "/api/settings/test-notify", {})
        assert st == 200 and j["ok"] is True
        assert any("测试通知" in t for t, _ in e.notify.sent)
        st, j = _post(port, "/api/settings/feedback", {"text": "测试反馈内容"})
        assert st == 200 and j["ok"] is True
        assert "测试反馈内容" in (tmp_path / "feedback.txt").read_text(encoding="utf-8")
        st, _ = _post(port, "/api/settings/feedback", {"text": "  "})
        assert st == 400
        st, j = _get(port, "/api/settings/logs")
        assert st == 200 and isinstance(j.get("lines"), list)
        st, j = _post(port, "/api/chain/add", {"address": "0x1234567890abcdef", "label": "测试链上"})
        assert st == 200 and j["ok"] is True
        assert e.chain.eth_addrs.get("0x1234567890abcdef") == "测试链上"
        st, j = _get(port, "/api/chain")
        assert any(a.get("label") == "测试链上" for a in j.get("addresses", []))
        st, j = _get(port, "/api/settings")
        assert j.get("version")  # GET /api/settings 带 version（关于菜单）
    finally:
        ds.Handler.engine, ds.Handler.access = oe, oa
        srv.shutdown()
