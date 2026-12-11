"""健康监控补测：stale 超时判定、warmup 排除 stale、whale/chainwatch 失败上报、data_quality 缺口/重复计数。
阶段 2 子项 1 打回补强（审查 18:23 四项之一：补 sethealth/_health_status_for/data_quality 最小单测）。
"""
from __future__ import annotations

import time

from ui.dashboard_server import Engine


class _HealthNotify:
    def __init__(self):
        self.reports = []  # (key, ok, err)

    def send(self, text):  # Notifier.send 兼容
        pass

    def status(self):
        return {"ok": True}


def _eng_with_health(health: dict):
    eng = Engine.__new__(Engine)
    eng.lock = type("L", (), {"__enter__": lambda self: None, "__exit__": lambda *a: False})()
    eng.status = {"phase": "运行中", "last_cycle": 0, "errors": {}, "health": dict(health)}
    eng.health_timeouts = {
        "whale": 180,
        "chainwatch": 180,
        "market_tick": 30,
        "cycle": 1800,
        "news": 1800,
        "digest": 7200,
        "stocks": 300,
        "equity": 300,
        "warmup": 60,
    }
    eng.notify = _HealthNotify()
    return eng


def test_health_status_for_stale_and_unreachable():
    now = time.time()
    eng = _eng_with_health({})
    # 正常：ok 且最近成功 -> PASS
    hs = eng._health_status_for("market_tick", {"ok": True, "last_ok_ts": now, "err_count": 0})
    assert hs["ok"] is True and hs["status"] == "PASS"

    # ok=True 但超时未更新 -> STALE，ok 置 False
    stale = eng._health_status_for("market_tick", {"ok": True, "last_ok_ts": now - 200, "err_count": 0})
    assert stale["ok"] is False and stale["status"] == "STALE"

    # ok=False 且有错误 -> UNREACHABLE
    unreach = eng._health_status_for("whale", {"ok": False, "err": "连接失败", "last_err_ts": now, "err_count": 3})
    assert unreach["ok"] is False and unreach["status"] == "UNREACHABLE"
    assert unreach["err_count"] == 3


def test_warmup_excluded_from_stale():
    now = time.time()
    eng = _eng_with_health({})
    # warmup 只跑过一次、ok=True、last_ok 很旧 -> 不应 STALE，仍 PASS
    hs = eng._health_status_for("warmup", {"ok": True, "last_ok_ts": now - 700, "err_count": 0})
    assert hs["ok"] is True and hs["status"] == "PASS"
    # warmup ok=False -> UNREACHABLE，不进 stale
    hs2 = eng._health_status_for("warmup", {"ok": False, "err": "预热失败", "last_err_ts": now, "err_count": 1})
    assert hs2["ok"] is False and hs2["status"] == "UNREACHABLE"


def test_whale_failure_reported_false():
    """whale 采集失败应上报 ok=False 带错误，而非无条件 True。"""
    eng = _eng_with_health({"whale:0xabc": {"ok": True, "last_ok_ts": time.time(), "err_count": 0}})
    eng.sethealth("whale:0xabc", False, "Hyperliquid 抓取异常")
    h = eng.status["health"]["whale:0xabc"]
    assert h["ok"] is False
    assert h["err"] == "Hyperliquid 抓取异常"
    assert h["err_count"] == 1
    hs = eng._health_status_for("whale:0xabc", h)
    assert hs["status"] == "UNREACHABLE"


def test_chainwatch_failure_reported_false():
    eng = _eng_with_health({"chainwatch": {"ok": True, "last_ok_ts": time.time(), "err_count": 0}})
    eng.sethealth("chainwatch", False, "Etherscan 超时")
    h = eng.status["health"]["chainwatch"]
    assert h["ok"] is False and h["err_count"] == 1
    hs = eng._health_status_for("chainwatch", h)
    assert hs["status"] == "UNREACHABLE"


def test_data_quality_gap_and_duplicate_count(monkeypatch):
    """data_quality 对缺口与重复做计数（数据库层 predictions/trades/equity 指标）。"""
    eng = _eng_with_health({})

    class _DB:
        def all(self, sql, args=()):
            if "predictions" in sql:
                return [{"c": 100, "r": 40, "last_t": int(time.time() * 1000)}]
            if "trades" in sql:
                return [{"c": 50}]
            if "equity" in sql:
                return [{"last_ts": int(time.time() * 1000), "c": 10}]
            return []
        def run(self, *a, **k):
            pass

    eng.db = _DB()
    now_ms = int(time.time() * 1000)
    eng.prices = {
        "BTCUSDT": {"price": 100000.0, "ts": now_ms, "bars": []},
        "ETHUSDT": {"price": 3000.0, "ts": now_ms, "bars": []},
    }
    eng.hist5 = {"BTCUSDT": [(0, 1, 1, 1, 1, 1, 1000), (0, 1, 1, 1, 1, 1, 1000)]}
    eng.histd = {}

    dq = eng.data_quality()
    assert isinstance(dq, dict)
    assert "symbols" in dq and "db" in dq
    btc = dq["symbols"]["BTCUSDT"]
    assert btc["dup_count_5m"] == 1, btc  # 两条相同 ct 计为 1 条重复
    assert btc["gap_count_5m"] == 0, btc
    assert dq["db"]["predictions"]["total"] == 100
    assert dq["db"]["trades"]["total"] == 50
