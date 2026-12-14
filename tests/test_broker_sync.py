"""阶段 5 子项 4：券商模拟盘只读同步（默认禁用、GET 契约归一化、失败 stale、无下单路径）。"""
from __future__ import annotations

import inspect

import ui.broker_sync as bs
import ui.dashboard_server as ds
from ui.broker_sync import fetch_broker_positions, normalize_positions
from ui.dashboard_server import Engine


def test_normalize_positions_variants():
    payload = {"account_value": 123, "positions": [
        {"symbol": "btc", "size": "-2", "entry_px": "100", "leverage": 5},
        {"sym": "ETH", "side": "LONG", "qty": 3, "avg_px": 50},
        {"sym": "SOL", "direction": "空", "qty": 1},
        {"sym": "", "qty": 1},
        {"sym": "XRP", "qty": 0},
        "junk",
    ]}
    out = normalize_positions(payload)
    assert out["account_value"] == 123
    assert [(p["sym"], p["side"], p["qty"]) for p in out["positions"]] == [
        ("BTC", -1, 2.0), ("ETH", 1, 3.0), ("SOL", -1, 1.0)]


def test_fetch_broker_positions_get_only_and_failure(monkeypatch):
    seen = {}

    def fake_get(url, token=None, timeout=10.0):
        seen["url"] = url
        return {"positions": [{"sym": "NVDA", "qty": 10, "entry": 100}]}

    out = fetch_broker_positions("https://broker.example/paper/positions", "tok", fetcher=fake_get)
    assert out["ok"] is True and out["positions"][0]["sym"] == "NVDA"
    assert seen["url"].startswith("https://")

    def boom(url, token=None, timeout=10.0):
        raise RuntimeError("down")

    bad = fetch_broker_positions("https://broker.example/x", fetcher=boom)
    assert bad["ok"] is False and "down" in bad["error"]
    unconf = fetch_broker_positions("")
    assert unconf["configured"] is False


def test_broker_sync_module_has_no_write_methods():
    src = inspect.getsource(bs)
    # 只读适配器：不得出现写请求（POST/PUT/DELETE 下单类调用形态）
    for bad in ('method="POST"', "method='POST'", '"POST"', "place_order", "submit_order"):
        assert bad not in src, bad


def _engine():
    e = Engine.__new__(Engine)
    return e


def test_broker_panel_unconfigured_by_default(monkeypatch):
    monkeypatch.delenv("TB_BROKER_SYNC_URL", raising=False)
    out = _engine().broker_panel()
    assert out["configured"] is False and out["positions"] == [] and out["stale"] is True


def test_broker_panel_cache_and_stale_fallback(monkeypatch):
    monkeypatch.setenv("TB_BROKER_SYNC_URL", "https://broker.example/paper/positions")
    monkeypatch.delenv("TB_BROKER_SYNC_TOKEN", raising=False)
    calls = {"n": 0}

    def fake_fetch(url, token=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"ok": True, "configured": True, "positions": [{"sym": "NVDA", "side": 1, "qty": 1, "entry": 1}],
                    "fetched_at": 1000.0, "error": None}
        return {"ok": False, "configured": True, "positions": [], "fetched_at": 2000.0, "error": "down"}

    monkeypatch.setattr(ds, "_broker_fetch", fake_fetch)
    e = _engine()
    first = e.broker_panel()
    assert first["ok"] is True and first["positions"]
    second = e.broker_panel()
    assert calls["n"] == 1  # 60s 缓存命中
    # 缓存过期后拉取失败 → 回退上次成功并标 stale
    e._broker_cache["snap"] = (0.0, first)
    third = e.broker_panel()
    assert third["stale"] is True and third["positions"] and third["error"] == "down"


def test_risk_panel_includes_broker_separate_section(monkeypatch, tmp_path):
    monkeypatch.delenv("TB_BROKER_SYNC_URL", raising=False)
    import threading
    import time
    from ui.dashboard_server import JsonStore

    e = Engine.__new__(Engine)
    e.lock = threading.RLock()
    e.prices = {"BTCUSDT": {"price": 100.0}, "ETHUSDT": {"price": 100.0}}
    base = {"side": 0, "qty": 0.0, "entry": 0.0, "stop": 0.0, "realized": 0.0}
    e.pos = {k: {**base, "sym": "BTCUSDT" if k.startswith("BTC") else "ETHUSDT",
                 "hz": k.split("_")[1]} for k in ds.KEYS}
    e.status = {"last_cycle": time.time()}
    e.mypos = JsonStore(tmp_path / "my_positions.json", {
        "spot": {"principal": 0, "cash": 0, "fee": 0, "positions": []},
        "futures": {"principal": 0, "cash": 0, "fee": 0, "positions": []}, "equity_history": []})
    e.bn = type("B", (), {"ticker": lambda self, s: {"price": 100.0}})()
    e._funding_rate = lambda sym: None
    r = e.risk_panel()
    assert r["broker"]["configured"] is False
    assert r["sim_positions"] and r["manual_positions"] == []
    assert any(s["name"] == "券商模拟盘" for s in r["sources"])


def test_frontend_broker_section():
    # 第九版 impl 整页：券商只读同步段已随旧页面移除（后端 /api/risk broker 段保留，见上方端点用例）
    assert 'id="p-market"' in ds.PAGE and "289" not in ds.PAGE
    assert "renderRisk" not in ds.PAGE
