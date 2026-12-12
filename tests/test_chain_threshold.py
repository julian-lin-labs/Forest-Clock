"""排队项：链上噪音推送门槛（噪音标签停推 / 金额门槛 / 摘要汇总一行）。"""
from __future__ import annotations

import threading
import time
from datetime import datetime

import pytest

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
    return e


def _event(label="巨鲸转入", usd=150_000.0, ts=None):
    return {"ts": ts or time.time(), "dir": "in", "chain": "eth", "asset": "ETH",
            "amount": 10.0, "addr": "0x1234567890abcdef", "label": label,
            "txhash": "abcd1234", "usd_at": usd}


def _events(e):
    return e.db.all("SELECT * FROM alert_events ORDER BY id")


@pytest.mark.parametrize("label,usd,should_push,reason", [
    ("噪音1", 1_000_000.0, False, "noise_label"),      # 噪音标签：大额也不推
    ("噪音1·E", 52.0, False, "noise_label"),
    ("巨鲸转入", 99_999.0, False, "below_threshold"),  # 低于门槛
    ("巨鲸转入", 100_000.0, True, None),               # 恰达门槛
    ("巨鲸转入", 150_000.0, True, None),
])
def test_chain_push_gate(tmp_path, label, usd, should_push, reason):
    e = _engine(tmp_path)
    e._on_chain_event(_event(label=label, usd=usd))
    ev = _events(e)
    assert len(ev) == 1, "所有链上事件都应落盘"
    if should_push:
        assert len(e.notify.sent) == 1 and len(e.emails) == 1
        assert "attempted_resend_direct" in ev[0]["channels"]
    else:
        assert e.notify.sent == [] and e.emails == []
        assert f"suppressed:{reason}" in ev[0]["channels"]


def _digest_engine(tmp_path, chain_rows):
    e = Engine.__new__(Engine)
    e.lock = threading.RLock()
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
    e.chain = type("C", (), {"recent": lambda self, n=50: chain_rows})()
    e.db = DB(tmp_path / "history.db")
    return e


def test_digest_chain_summary_line(tmp_path):
    now = time.time()
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    rows = [
        {"ts": now, "usd_at": 150_000.0, "label": "巨鲸转入"},          # 今日大额 → 计入
        {"ts": now, "usd_at": 200_000.0, "label": "噪音1"},              # 噪音标签 → 摘要排除
        {"ts": now, "usd_at": 50_000.0, "label": "巨鲸转入"},            # 未达门槛
        {"ts": midnight - 3600, "usd_at": 500_000.0, "label": "巨鲸转入"},  # 昨日→ 不计今日
    ]
    out = _digest_engine(tmp_path, rows).digest()
    line = [ln for ln in out.splitlines() if "链上大额变动" in ln]
    assert line and "1 笔" in line[0] and "150,000" in line[0]


def test_digest_no_chain_line_when_no_big_moves(tmp_path):
    now = time.time()
    rows = [{"ts": now, "usd_at": 10_000.0, "label": "巨鲸转入"}]
    out = _digest_engine(tmp_path, rows).digest()
    assert "链上大额变动" not in out
