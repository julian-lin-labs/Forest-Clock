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
    d = Engine._own_degraded({"collect_streak": 5}, {}, None, 10, 0, 300)  # 超过启动宽限才判降级
    assert [x[0] for x in d] == ["collect_streak"]
    assert Engine._own_degraded({"collect_streak": 5}, {}, None, 10, 0, 60) == []  # 宽限内不报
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
    e._own_metrics()["boot_ts"] -= 300  # 越过启动宽限（预热期失败不报）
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
    e._own_metrics()["boot_ts"] -= 300  # 越过启动宽限
    e._own_metrics()["collect_streak"] = 6
    out = e.digest()
    assert "数据异常：采集连续失败 6 轮" in out


def test_health_error_and_recovery_dual_channel(tmp_path, no_test_mode):
    e = _engine(tmp_path)
    sent = []
    e.notify = _Notify()
    e.notify.token, e.notify.chat = "tok123", "999"
    import ui.dashboard_server as _ds
    _orig_tg = _ds.tg_call
    _ds.tg_call = lambda token, method, data, timeout=20: (sent.append(("tg", data["text"])), {"ok": True})[1]
    # 生产「有凭据就直发」：桩须暴露 token/chat，才走 _health_tg 直发路径（否则按队列语义走 notify.send）
    e.notify = type("_N", (), {"token": "tok123", "chat": "999",
                               "send": lambda self, text, **kw: sent.append(("tg", text)),
                               "status": lambda self: {"tg_ok": 10, "tg_fail": 0, "tg_queue_depth": 0}})()
    try:
        _run_health_dual(e, tmp_path, sent)
    finally:
        _ds.tg_call = _orig_tg


def _run_health_dual(e, tmp_path, sent):
    emails = []
    e._send_email = lambda text, subject="": (emails.append((subject, text)), True)[1]
    recorded = []
    e._record_alert_event = lambda *a, **k: recorded.append((a, k))
    state = {"degraded": [{"id": "collect", "text": "数据异常：采集连续失败 6 轮"}]}
    e.own_health_snapshot = lambda: dict(state)
    e._check_own_health_alerts()
    assert len(sent) == 1 and len(emails) == 1 and "数据出问题了" in emails[0][1]  # 报错双通道
    assert len(emails[0][1]) < 300  # 报错说人话、不截断（一条完整人话，不是半句）
    e._check_own_health_alerts()
    assert len(sent) == 1 and len(emails) == 1  # 24h 内不重复
    state["degraded"] = []
    e._check_own_health_alerts()
    assert len(sent) == 2 and len(emails) == 2 and "已恢复" in emails[1][1]  # 恢复双通道
    assert any(str(k.get("channels", "")).find("own_health_recovery") >= 0 for _a, k in recorded)
    e._check_own_health_alerts()
    assert len(sent) == 2 and len(emails) == 2  # 恢复只报一次
    # 抑制状态必须落盘：换一个 Engine 实例（等价重启）不能再报一遍
    e2 = _engine(tmp_path)
    sent2, emails2 = [], []
    _orig = ds.tg_call
    ds.tg_call = lambda token, method, data, timeout=20: (sent2.append(data["text"]), {"ok": True})[1]
    try:
        e2._send_email = lambda text, subject="": (emails2.append(text), True)[1]
        e2._record_alert_event = lambda *a, **k: None
        e2.own_health_snapshot = lambda: {"degraded": []}
        e2._check_own_health_alerts()
    finally:
        ds.tg_call = _orig
    assert not emails2  # 重启后不重复轰炸


def test_health_notify_reports_channel_outcomes(tmp_path, no_test_mode):
    """电报直发失败/无凭据都要在通道结果里写明（不许沉默吞掉），且邮件照发。"""
    e = _engine(tmp_path)
    emails = []
    e._send_email = lambda text, subject="": (emails.append(text), True)[1]
    import ui.dashboard_server as _ds
    _orig = _ds.tg_call

    def _boom(*a, **k):
        raise OSError("tg down")
    _ds.tg_call = _boom
    try:
        e.notify = None  # 无队列桩 → 走直发路径，验证失败被如实记录
        e._tg_creds = lambda: ("tok", "chat")  # 凭据注入：与本机有无 telegram.json 无关
        st = e._health_notify("x", "subj")
    finally:
        _ds.tg_call = _orig
    assert st.startswith("telegram:error:") and "email:sent" in st and len(emails) == 1


def test_feedback_error_alert_is_plain_language(tmp_path):
    """反馈循环报错文案：路径翻成「行情数据库」、去掉异常类名、不截断。"""
    e = _engine(tmp_path)
    raw = "反馈循环最近运行失败：RuntimeError: /home/julian/forest-clock/data/dashboard/history.db 在 as-of 前无 predictions 记录"
    out = e._human_degraded("feedback_error", raw)
    assert "/home/julian" not in out and "RuntimeError" not in out and "predictions" not in out
    assert "预测复盘循环" in out and "行情数据库" in out
    long_raw = "反馈循环最近运行失败：ValueError: " + "很长的说明" * 40
    assert e._human_degraded("feedback_error", long_raw).endswith("很长的说明")  # 不截断


def test_collect_streak_boot_grace():
    m = {"collect_streak": 6}
    assert Engine._own_degraded(m, {}, None, 10, 0, 30) == []  # 启动 30 秒内预热失败不报
    out = Engine._own_degraded(m, {}, None, 10, 0, 300)
    assert [i for i, _t in out] == ["collect_streak"]


def test_health_notify_dual_channel_never_silently_skips(tmp_path, monkeypatch, no_test_mode):
    """回归：健康报错/恢复必须电报+邮件各走一次，且真实结果写进 alert_events。

    历史坑：电报曾整条不达而邮件正常（异常被 `except: pass` 吞），台账却写死
    「channels=telegram+email」看不出真假。现在两通道结果都要落盘可核。
    """
    e = _engine(tmp_path)
    emails, recorded, direct = [], [], []
    e.notify = type("_N", (), {"token": "tok123", "chat": "999",
                               "send": lambda self, text, **kw: None})()
    e._send_email = lambda text, subject="": (emails.append(subject), True)[1]
    e._record_alert_event = lambda *a, **k: recorded.append((a, k))
    monkeypatch.setattr(ds, "tg_call",
                        lambda token, method, data, timeout=20: (direct.append(data["text"]), {"ok": True})[1])
    state = {"degraded": [{"id": "collect_streak", "text": "采集连续失败 6 轮"}]}
    e.own_health_snapshot = lambda: dict(state)
    e._check_own_health_alerts()
    assert len(direct) == 1 and len(emails) == 1  # 双通道都真的走了发送
    chans = recorded[0][1]["channels"]
    assert "own_health_alert" in chans and "telegram:" in chans and "email:" in chans
    assert "telegram:skipped" not in chans and "email:skipped;" not in chans  # 不能是「跳过了」


def test_health_notify_reports_channel_failure_explicitly(tmp_path, monkeypatch, no_test_mode):
    """电报失败要被看见：台账落 telegram:failed，邮件照发不受牵连。"""
    e = _engine(tmp_path)
    emails, recorded = [], []
    e.notify = type("_N", (), {"token": "tok123", "chat": "999",
                               "send": lambda self, text, **kw: None})()
    e._send_email = lambda text, subject="": (emails.append(subject), True)[1]
    e._record_alert_event = lambda *a, **k: recorded.append((a, k))
    monkeypatch.setattr(ds, "tg_call", lambda *a, **k: {"ok": False})
    e.own_health_snapshot = lambda: {"degraded": [{"id": "collect_streak", "text": "采集连续失败 6 轮"}]}
    e._check_own_health_alerts()
    assert len(emails) == 1
    assert "telegram:failed" in recorded[0][1]["channels"]


def test_health_alert_suppression_survives_restart(tmp_path):
    e1 = _engine(tmp_path)
    e1.notify = _Notify()
    sent1 = []
    e1._send_email = lambda text, subject="": (sent1.append(subject), True)[1]
    e1._record_alert_event = lambda *a, **k: None
    e1.own_health_snapshot = lambda: {"degraded": [{"id": "collect_streak", "text": "采集连续失败 5 轮"}]}
    e1._check_own_health_alerts()
    assert len(sent1) == 1
    # 模拟重启：新实例（同 dir）不应在 24h 内重复告警同一项
    e2 = _engine(tmp_path)
    e2.notify = _Notify()
    sent2 = []
    e2._send_email = lambda text, subject="": (sent2.append(subject), True)[1]
    e2._record_alert_event = lambda *a, **k: None
    e2.own_health_snapshot = lambda: {"degraded": [{"id": "collect_streak", "text": "采集连续失败 5 轮"}]}
    e2._check_own_health_alerts()
    assert sent2 == []
    # 恢复后状态清除并落盘：再出现同项可重新告警
    e2.own_health_snapshot = lambda: {"degraded": []}
    e2._check_own_health_alerts()
    assert len(sent2) == 1 and "已恢复" in sent2[0]


def _prod_preset(e):
    """按生产 Engine.__init__ 预置 _own_m（单测桩此前绕过了这一路径，导致回读 bug 测不出来）。"""
    import time as _time
    e._own_m = {"boot_ts": _time.time(), "collect_ok": 0, "collect_err": 0, "collect_streak": 0,
                "push_attempted": 0, "push_suppressed": 0, "health_alerted_at": {}}
    return e


def test_prod_init_path_loads_saved_health_state(tmp_path):
    """生产路径（__init__ 已预置 _own_m）重启后必须回读落盘抑制状态，否则同类报错每次重启重复轰炸。"""
    e1 = _prod_preset(_engine(tmp_path))
    sent1 = []
    e1._send_email = lambda text, subject="": (sent1.append(subject), True)[1]
    e1._record_alert_event = lambda *a, **k: None
    e1.own_health_snapshot = lambda: {"degraded": [{"id": "collect_streak", "text": "采集连续失败 5 轮"}]}
    e1._check_own_health_alerts()
    assert len(sent1) == 1
    assert (tmp_path / "own_health_alert_state.json").exists()
    # 模拟生产重启：新实例同样预置空 _own_m，必须靠落盘文件抑制重复告警
    e2 = _prod_preset(_engine(tmp_path))
    sent2 = []
    e2._send_email = lambda text, subject="": (sent2.append(subject), True)[1]
    e2._record_alert_event = lambda *a, **k: None
    e2.own_health_snapshot = lambda: {"degraded": [{"id": "collect_streak", "text": "采集连续失败 5 轮"}]}
    e2._check_own_health_alerts()
    assert sent2 == []


def test_health_retry_only_failed_channel(tmp_path, monkeypatch, no_test_mode):
    """电报首发失败、邮件成功：下一轮只补发电报，邮件不重发；双通道都成功后恢复通知双发。"""
    e = _engine(tmp_path)
    emails, recorded, tg_tries = [], [], []
    e.notify = type("_N", (), {"token": "tok123", "chat": "999",
                               "send": lambda self, text, **kw: None})()
    e._send_email = lambda text, subject="": (emails.append(subject), True)[1]
    e._record_alert_event = lambda *a, **k: recorded.append((a, k))

    def _tg(token, method, data, timeout=20):
        tg_tries.append(data["text"])
        if len(tg_tries) == 1:
            raise OSError("tg down")
        return {"ok": True}
    monkeypatch.setattr(ds, "tg_call", _tg)
    state = {"degraded": [{"id": "collect_streak", "text": "采集连续失败 6 轮"}]}
    e.own_health_snapshot = lambda: dict(state)
    e._check_own_health_alerts()
    assert len(tg_tries) == 1 and len(emails) == 1
    assert "telegram:error:OSError" in recorded[0][1]["channels"] and "email:sent" in recorded[0][1]["channels"]
    e._check_own_health_alerts()  # 第二轮：只补发电报
    assert len(tg_tries) == 2 and len(emails) == 1
    assert "telegram:sent" in recorded[1][1]["channels"] and "email:skipped:not_pending" in recorded[1][1]["channels"]
    e._check_own_health_alerts()  # 第三轮：双通道都已送达，不再发送
    assert len(tg_tries) == 2 and len(emails) == 1
    state["degraded"] = []
    e._check_own_health_alerts()  # 恢复：双通道各发一条已恢复
    assert len(tg_tries) == 3 and len(emails) == 2 and "已恢复" in emails[1]
