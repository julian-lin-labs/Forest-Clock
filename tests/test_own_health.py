"""阶段 6 子项 5：自身健康监控（计数/降级判定/告警去重/摘要行）。"""
from __future__ import annotations

import threading

import ui.dashboard_server as ds
from ui.dashboard_server import DB, Engine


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

    def status(self):
        return {"tg_ok": 10, "tg_fail": 0, "tg_queue_depth": 0}


def _engine(tmp_path):
    e = Engine.__new__(Engine)
    e.lock = threading.RLock()
    e.db = DB(tmp_path / "history.db")
    e.dir = tmp_path
    e.notify = _Notify()
    e.status = {"phase": "运行中", "last_cycle": 0, "errors": {}, "health": {}}
    return e


def test_push_counting(tmp_path):
    e = _engine(tmp_path)
    e._record_alert_event("fast_move", "k1", 1, "x", channels="importance:normal;attempted_resend_direct")
    e._record_alert_event("fast_move", "k2", 1, "x", channels="importance:normal;suppressed:ack")
    e._record_alert_event("health", "k3", None, "x", channels="importance:normal;own_health_alert")
    m = e._own_metrics()
    assert m["push_attempted"] == 1 and m["push_suppressed"] == 1


def test_degraded_rules():
    base = {"collect_streak": 0}
    assert Engine._own_degraded(base, {}, None, 10, 0, 100) == []
    d = Engine._own_degraded({"collect_streak": 5}, {}, None, 10, 0, 100)
    assert [x[0] for x in d] == ["collect_streak"]
    d = Engine._own_degraded(base, {}, None, 5, 5, 100)
    assert [x[0] for x in d] == ["tg_fail_rate"]
    d = Engine._own_degraded(base, {"error": "boom", "last_run_at": "2026-12-12T01:00:00+00:00",
                                    "last_success_at": "2026-12-11T01:00:00+00:00"}, 3600, 10, 0, 100)
    assert any(x[0] == "feedback_error" for x in d)
    d = Engine._own_degraded(base, {}, 27 * 3600, 10, 0, 100)
    assert [x[0] for x in d] == ["feedback_stale"]
    d = Engine._own_degraded(base, {}, None, 10, 0, 27 * 3600)
    assert [x[0] for x in d] == ["feedback_never"]


def test_cycle_failure_streak_alerts_once(tmp_path):
    e = _engine(tmp_path)
    e.hist5 = {"BTCUSDT": [1]}
    def _boom():
        raise RuntimeError("collect down")
    e.cycle = _boom
    for _ in range(6):
        e._cycle_once()
    m = e._own_metrics()
    assert m["collect_err"] == 6 and m["collect_streak"] == 6
    alerts = [t for t in e.notify.sent if "数据出问题了" in t]  # fc_digest.format_alert(system) 文案
    assert len(alerts) == 1  # 24h 去重：只告警一次
    snap = e.own_health_snapshot()
    assert any(d["id"] == "collect_streak" for d in snap["degraded"])
    assert snap["collect"]["success_rate"] == 0.0


def _digest_engine(tmp_path):
    e = Engine.__new__(Engine)
    e.lock = threading.RLock()
    e.dir = tmp_path
    e.notify = _Notify()
    e.prices = {}
    e.pred = {}
    e.stock_q = {}
    e._sl = []
    e.stock_list = lambda: []
    e.pos = {k: {"side": 0, "qty": 0, "entry": 0, "price": 0, "hz": "short", "sym": "BTCUSDT",
                 "realized": 0, "exit_ms": 0, "flat_reason": "", "trades": []} for k in ds.KEYS}
    e.status = {"phase": "运行中", "last_cycle": 0, "errors": {}, "health": {}}
    e.news = type("N", (), {"items": [], "highlights": lambda self: [], "stock_items": []})()
    e.watchlist = type("WL", (), {"list": lambda self: [], "get": lambda self, a: None})()
    e.models = {k: type("M", (), {"st_wf": lambda self: {"n": 0, "neff": 0},
                                   "st_live": lambda self: {"n": 0}})() for k in ds.KEYS}
    e.chain = type("C", (), {"recent": lambda self, n=50: []})()
    e.db = DB(tmp_path / "history.db")
    return e


def test_digest_health_line_only_when_degraded(tmp_path):
    e = _digest_engine(tmp_path)
    assert "数据异常" not in e.digest()  # 正常不刷屏（第三版模板：情况板块）
    e._own_metrics()["collect_streak"] = 6
    out = e.digest()
    assert "数据异常：采集连续失败 6 轮" in out
