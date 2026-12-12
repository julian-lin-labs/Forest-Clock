"""阶段 6 子项 2：告警类型级开关 TB_ALERT_PUSH_<TYPE>=0 只落盘不推送。"""
from __future__ import annotations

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


def _engine(tmp_path):
    e = Engine.__new__(Engine)
    e.db = DB(tmp_path / "history.db")
    e.notify = _Notify()
    e.emails = []
    e._send_email = lambda text, subject="": e.emails.append(subject)
    e.watchlist = type("WL", (), {"get": lambda self, a: None})()
    return e


def _events(e):
    return e.db.all("SELECT * FROM alert_events ORDER BY id")


def test_fast_move_disabled_by_config(tmp_path, monkeypatch):
    monkeypatch.setenv("TB_ALERT_PUSH_FAST_MOVE", "0")
    e = _engine(tmp_path)
    e._alert_push("fast_move", "BTCUSDT:1", 1, "急涨", symbol="BTCUSDT", price=100.0)
    assert e.notify.sent == [] and e.emails == []
    ev = _events(e)
    assert len(ev) == 1 and "suppressed:disabled_by_config" in ev[0]["channels"]
    monkeypatch.setenv("TB_ALERT_PUSH_FAST_MOVE", "1")
    e._alert_push("fast_move", "BTCUSDT:1", 1, "急涨", symbol="BTCUSDT", price=100.0)
    assert len(e.notify.sent) == 1


def test_whale_and_chain_disabled_by_config(tmp_path, monkeypatch):
    e = _engine(tmp_path)
    monkeypatch.setenv("TB_ALERT_PUSH_WHALE", "0")
    e._on_whale_event({"kind": "开仓", "coin": "BTC", "side": "多", "label": "巨鲸1号",
                       "address": "0xabc", "szi": 1.0, "prev_szi": 0.0, "delta_szi": 1.0,
                       "entry_px": 50000.0, "delta_usd": 50000.0, "ts": 1700000000})
    assert e.notify.sent == [] and e.emails == []
    monkeypatch.setenv("TB_ALERT_PUSH_CHAIN", "0")
    e._on_chain_event({"ts": 1700000000, "dir": "in", "chain": "eth", "asset": "ETH",
                       "amount": 10.0, "addr": "0x1234", "label": "巨鲸转入",
                       "txhash": "ab12", "usd_at": 500000.0})
    assert e.notify.sent == [] and e.emails == []
    ev = _events(e)
    assert len(ev) == 2
    assert all("suppressed:disabled_by_config" in r["channels"] for r in ev)


def test_default_enabled(monkeypatch):
    for t in ds.ALERT_TYPES:
        monkeypatch.delenv(f"TB_ALERT_PUSH_{t.upper()}", raising=False)
        assert ds._alert_type_enabled(t) is True
