"""阶段 4 子项 1：alert_events 事件级历史落盘（六类触发点 + 通道结果 + 保留期清理）。"""
from __future__ import annotations

import collections
import time
from types import SimpleNamespace

import pytest

import ui.dashboard_server as ds
from ui.dashboard_server import DB, Engine


class _Notify:
    """记录 send 调用；channels 标注走真实属性（enabled/email_ok/_email_allowed_now）。"""

    def __init__(self, email_allowed=True):
        self.sent = []
        self.enabled = True
        self.weixin_target = ""
        self.email_ok = True
        self._allowed = email_allowed

    def send(self, text, **kw):
        self.sent.append((text, kw))

    def _email_allowed_now(self, *a, **k):
        return self._allowed


class _Bn:
    def klines(self, sym, interval, limit, ttl=120):
        return [(0, 100.0, 100.0, 90.0)]  # 高点 100


def _engine(tmp_path, notify=None):
    e = Engine.__new__(Engine)
    e.db = DB(tmp_path / "history.db")
    e.dir = str(tmp_path)
    # 免打扰窗口避开当前时刻：避免 CI（UTC 凌晨）落在默认 20:05-07:55 静默窗导致用例时好时坏
    import json as _json, time as _time
    _lt = _time.localtime()
    _start = (_lt.tm_hour * 60 + _lt.tm_min + 60) % 1440
    _end = (_start + 60) % 1440
    _hh = lambda m: f"{m // 60:02d}:{m % 60:02d}"
    (tmp_path / "notify_settings.json").write_text(_json.dumps(
        {"tg": True, "email": True, "hourly": True, "dnd_start": _hh(_start), "dnd_end": _hh(_end)}), encoding="utf-8")

    e.notify = notify or _Notify()
    e.pbuf = {}
    e.last_alert = {}
    e.last_dip = {}
    e.last_round = {}
    e.prev_price = {}
    e.bn = _Bn()
    return e


def _events(e):
    return e.db.all("SELECT * FROM alert_events ORDER BY id")


def test_fast_move_event_recorded_and_cooldown_no_duplicate(tmp_path):
    e = _engine(tmp_path)
    base = time.time() - ds.ALERT_WINDOW - 5
    e.pbuf["BTCUSDT"] = collections.deque([(base, 100.0)])
    e._fast_alert("BTCUSDT", 110.0)
    assert len(e.notify.sent) == 1
    ev = _events(e)
    assert len(ev) == 1
    r = ev[0]
    assert r["type"] == "fast_move" and r["key"] == "BTCUSDT:+1" and r["direction"] == 1
    assert r["symbol"] == "BTCUSDT" and r["price"] == 110.0 and r["ts"] > 0
    assert "上涨" in r["summary"]
    assert "telegram:queued" in r["channels"] and "email:queued" in r["channels"]
    # 冷却内再触发不重复推送、也不重复落盘
    e.pbuf["BTCUSDT"] = collections.deque([(base, 100.0)])
    e._fast_alert("BTCUSDT", 111.0)
    assert len(e.notify.sent) == 1 and len(_events(e)) == 1


def test_dip_and_round_events(tmp_path):
    e = _engine(tmp_path)
    e._dip_alert("ETHUSDT", 90.0)  # 从高点 100 回撤 -10%
    assert len(e.notify.sent) == 1
    ev = _events(e)
    assert ev[0]["type"] == "dip" and ev[0]["direction"] == -1 and ev[0]["price"] == 90.0

    e.prev_price["BTCUSDT"] = 99_500.0
    e._round_alert("BTCUSDT", 100_500.0)
    assert e.notify.sent[-1][1] == {"email": False}
    ev = _events(e)
    rnd = [x for x in ev if x["type"] == "round_level"]
    assert len(rnd) == 1 and rnd[0]["key"] == "BTCUSDT:100000" and rnd[0]["direction"] == 1
    assert "email:disabled_by_rule" in rnd[0]["channels"]


def test_news_event_and_dedup_unchanged(tmp_path):
    e = _engine(tmp_path)
    e.db.run("INSERT OR IGNORE INTO alerts(key,ts) VALUES('dummy',1)")  # 非首次运行
    now = time.time()
    e.news = SimpleNamespace(items=[{
        "title": "测试大新闻", "sev": "高", "impact": 35, "tags": ["BTC"],
        "ts": now, "src": ["测试"], "link": "https://example.com", "n": 1}])
    e.news_alerts()
    assert len(e.notify.sent) == 1
    ev = _events(e)
    assert len(ev) == 1 and ev[0]["type"] == "news" and ev[0]["direction"] == 1
    assert ev[0]["symbol"] == "BTC" and len(ev[0]["key"]) == 16
    e.news_alerts()  # 旧 alerts 去重账本仍生效：不重复推送、不重复落盘
    assert len(e.notify.sent) == 1 and len(_events(e)) == 1


def test_whale_and_chain_events_with_channel_results(tmp_path):
    e = _engine(tmp_path)
    emails = []
    e._send_email = lambda text, subject="": emails.append(subject)
    e.watchlist = SimpleNamespace(get=lambda addr: SimpleNamespace(notify_tg=True, notify_email=False))
    e._on_whale_event({
        "ts": int(time.time()), "kind": "新开仓", "coin": "BTC", "side": "多",
        "label": "1号", "address": "0xabc", "prev_szi": 0.0, "szi": 2.0,
        "delta_usd": 1000.0, "entry_px": 50000.0})
    assert emails == []  # notify_email=False → 不直发邮件
    assert _events(e) == []  # 普通事件进 10 分钟缓冲，落盘在冲刷时
    e._flush_whale_batch("0xabc")
    assert emails == []  # 冲刷后仍不发邮件（配置关）
    ev = _events(e)
    assert ev[-1]["type"] == "whale" and ev[-1]["direction"] == 1 and ev[-1]["symbol"] == "BTC"
    assert "telegram:queued" in ev[-1]["channels"] and "email:disabled_by_config" in ev[-1]["channels"]

    e._on_chain_event({
        "ts": time.time(), "dir": "in", "chain": "eth", "asset": "ETH",
        "amount": 1.5, "addr": "0x1234567890abcdef", "label": "噪音1", "txhash": "abcd"})
    # 链上「噪音」标签：只落盘不推送（阶段 5 排队项门槛决策）
    assert emails == []
    ev = _events(e)
    assert ev[-1]["type"] == "chain" and ev[-1]["direction"] is None
    assert "suppressed:noise_label" in ev[-1]["channels"]


def test_dnd_email_suppressed_recorded(tmp_path):
    e = _engine(tmp_path, notify=_Notify(email_allowed=False))
    base = time.time() - ds.ALERT_WINDOW - 5
    e.pbuf["ETHUSDT"] = collections.deque([(base, 100.0)])
    e._fast_alert("ETHUSDT", 90.0)
    ev = _events(e)
    assert ev[0]["direction"] == -1
    assert "email:suppressed_dnd" in ev[0]["channels"]


def test_quiet_hours_suppresses_normal_alerts_only(tmp_path):
    """免打扰：非重要关口/巨鲸合并夜间只落盘不推；重要事件与健康告警不受影响。"""
    e = _engine(tmp_path)
    e.dir = tmp_path
    e._in_quiet_hours = lambda now=None: True
    e.prev_price["BTCUSDT"] = 48_500.0
    e._round_alert("BTCUSDT", 49_100.0)
    ev = _events(e)
    assert len(e.notify.sent) == 0 and "suppressed:quiet_hours" in ev[-1]["channels"]
    e.prev_price["BTCUSDT"] = 50_100.0
    e._round_alert("BTCUSDT", 49_100.0)  # 跨两档，夜间仍不推
    assert len(e.notify.sent) == 0
    # 白天恢复推送（换新档位，避开关口当日冷却）
    e._in_quiet_hours = lambda now=None: False
    e.prev_price["BTCUSDT"] = 51_500.0
    e._round_alert("BTCUSDT", 52_100.0)
    assert len(e.notify.sent) == 1


def test_quiet_hours_whale_batch_written_but_not_pushed(tmp_path):
    e = _engine(tmp_path)
    e.dir = tmp_path
    e._in_quiet_hours = lambda now=None: True
    e._send_email = lambda text, subject="": True
    e.watchlist = SimpleNamespace(get=lambda addr: SimpleNamespace(notify_tg=True, notify_email=True))
    e._on_whale_event({"ts": int(time.time()), "kind": "新开仓", "coin": "BTC", "side": "多",
                       "label": "1号", "address": "0xabc", "prev_szi": 0.0, "szi": 2.0,
                       "delta_usd": 1000.0, "entry_px": 50000.0})
    e._flush_whale_batch("0xabc")
    assert len(e.notify.sent) == 0  # 夜间不推
    ev = _events(e)
    assert ev[-1]["type"] == "whale" and "suppressed:quiet_hours" in ev[-1]["channels"]  # 仍落盘


def test_record_without_db_does_not_break_push():
    """无 db 属性的替身引擎（存量单测形态）仍能正常推送，落盘静默跳过。"""
    e = Engine.__new__(Engine)
    e.notify = _Notify()
    e.pbuf = {"BTCUSDT": collections.deque([(time.time() - ds.ALERT_WINDOW - 5, 100.0)])}
    e.last_alert = {}
    e._fast_alert("BTCUSDT", 120.0)
    assert len(e.notify.sent) == 1


def test_prune_alert_events_retention(tmp_path):
    db = DB(tmp_path / "history.db")
    now = ds.now_ms()
    old = now - 100 * 86400_000
    for ts in (old, now - 86400_000, now):
        db.run("INSERT INTO alert_events(ts,type,key) VALUES(?,?,?)", (ts, "fast_move", "k"))
    deleted = db.prune_alert_events(now - 90 * 86400_000)
    assert deleted == 1
    left = db.all("SELECT ts FROM alert_events ORDER BY ts")
    assert [r["ts"] for r in left] == [now - 86400_000, now]
    db.c.close()


def test_event_direction_mapping():
    assert ds._event_direction("多") == 1
    assert ds._event_direction("空") == -1
    assert ds._event_direction(-2.5) == -1
    assert ds._event_direction("平仓") is None
    assert ds._event_direction(None) is None
