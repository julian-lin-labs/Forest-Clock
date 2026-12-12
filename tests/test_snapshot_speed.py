"""阶段 7 第一验收修复：/api/state 慢根因（_px 网络请求）与缓存回归。"""
from __future__ import annotations

import threading

from ui.dashboard_server import Engine


def test_px_prefers_memory_price_no_network():
    e = Engine.__new__(Engine)
    e.prices = {"BTCUSDT": {"price": 123.5}}
    class _Bn:
        def ticker(self, sym):
            raise AssertionError("不应打网络请求")
    e.bn = _Bn()
    assert e._px("BTC") == 123.5


def test_snapshot_cache_ttl_and_ts_refresh():
    e = Engine.__new__(Engine)
    e.lock = threading.RLock()
    calls = {"n": 0}
    def _build():
        calls["n"] += 1
        return {"ts": 0, "v": calls["n"]}
    e._build_snapshot = _build
    a = e.snapshot()
    b = e.snapshot()
    assert calls["n"] == 1 and a["v"] == b["v"] == 1
    assert a["ts"] > 0 and b["ts"] >= a["ts"]


def test_risk_panel_cache():
    e = Engine.__new__(Engine)
    calls = {"n": 0}
    def _build():
        calls["n"] += 1
        return {"v": calls["n"]}
    e._build_risk_panel = _build
    assert e.risk_panel()["v"] == 1
    assert e.risk_panel()["v"] == 1
    assert calls["n"] == 1
