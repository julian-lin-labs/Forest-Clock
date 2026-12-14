"""阶段 4 子项 4：账户风险面板（只读聚合、保证金/强平距离、资金费预估、as_of/stale）。"""
from __future__ import annotations

import json
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

import ui.dashboard_server as ds
from ui.dashboard_server import Engine, Handler, JsonStore


class _Bn:
    PRICES = {"BTCUSDT": 110000.0, "ETHUSDT": 3000.0}

    def ticker(self, sym):
        return {"price": self.PRICES[sym]}


def _engine(tmp_path, last_cycle_age=10):
    e = Engine.__new__(Engine)
    e.lock = threading.RLock()
    e.prices = {"BTCUSDT": {"price": 110000.0}, "ETHUSDT": {"price": 3000.0}}
    base = {"side": 0, "qty": 0.0, "entry": 0.0, "stop": 0.0, "realized": 0.0}
    e.pos = {
        # 空单：qty .1 @100000，现价110000，上方止损 121000（距现价 +10%）
        "BTC_short": {**base, "sym": "BTCUSDT", "hz": "short", "side": -1, "qty": 0.1, "entry": 100000.0, "stop": 121000.0},
        # 多单长线：无止损
        "BTC_long": {**base, "sym": "BTCUSDT", "hz": "long", "side": 1, "qty": 0.05, "entry": 100000.0, "stop": 0.0},
        "ETH_short": {**base, "sym": "ETHUSDT", "hz": "short"},
        "ETH_long": {**base, "sym": "ETHUSDT", "hz": "long"},
    }
    e.status = {"last_cycle": time.time() - last_cycle_age}
    e.bn = _Bn()
    e.mypos = JsonStore(tmp_path / "my_positions.json", {
        "spot": {"principal": 0.0, "cash": 0.0, "fee": 0.0005, "positions": []},
        "futures": {"principal": 10000.0, "cash": 9000.0, "fee": 0.0005, "positions": [
            {"id": 1, "sym": "BTC", "side": 1, "qty": 0.1, "entry": 100000.0, "leverage": 10, "margin": 1000.0, "ts": 0}]},
        "equity_history": [],
    })
    e._funding_rate = lambda sym: {"BTCUSDT": 0.001, "ETHUSDT": -0.0005}.get(sym)
    return e


def test_risk_panel_sim_positions_and_funding(tmp_path):
    r = _engine(tmp_path).risk_panel()
    assert r["stale"] is False and r["as_of"]
    by_key = {p["key"]: p for p in r["sim_positions"]}
    sh = by_key["BTC_short"]
    assert sh["notional"] == pytest.approx(11000.0) and sh["margin"] == pytest.approx(11000.0)
    assert sh["upnl"] == pytest.approx(-1000.0)
    assert sh["stop_distance_pct"] == pytest.approx(10.0)
    # 空单收资金费：预估为负支出（收入）= side(-1) * 11000 * 0.001
    assert sh["funding_est_8h"] == pytest.approx(-11.0)
    lo = by_key["BTC_long"]
    assert lo["stop_distance_pct"] is None and lo["funding_est_8h"] == pytest.approx(5.5)
    assert r["totals"]["sim_notional"] == pytest.approx(11000.0 + 5500.0)
    assert r["totals"]["funding_est_8h_total"] == pytest.approx(-11.0 + 5.5 + 11.0)  # 含手动合约多单预估 +11


def test_risk_panel_manual_liq_distance(tmp_path):
    r = _engine(tmp_path).risk_panel()
    mp = [p for p in r["manual_positions"] if p["account"] == "futures"]
    assert len(mp) == 1
    # 10x 多单 entry 100000 → liq 近似 90000，现价 110000，距离 20000/110000
    assert mp[0]["liq"] == pytest.approx(90000.0)
    assert mp[0]["liq_distance_pct"] == pytest.approx(20000 / 110000 * 100, abs=1e-3)
    assert mp[0]["margin"] == pytest.approx(1000.0)
    assert r["manual"]["futures_margin"] == pytest.approx(1000.0)
    assert r["totals"]["manual_futures_margin"] == pytest.approx(1000.0)


def test_risk_panel_stale_when_cycle_old(tmp_path):
    r = _engine(tmp_path, last_cycle_age=3 * ds.CYCLE_SEC).risk_panel()
    assert r["stale"] is True and r["stale_sec"] > 2 * ds.CYCLE_SEC
    assert any(s["name"] == "资金费率" for s in r["sources"])


def test_funding_rate_cache_and_failure_fallback(tmp_path):
    e = _engine(tmp_path)
    calls = {"n": 0}

    class _Client:
        fail = False

        def get(self, path, params):
            calls["n"] += 1
            if self.fail:
                raise RuntimeError("down")
            return {"lastFundingRate": "0.0002"}

    cli = _Client()
    e._funding_client = cli
    del e.__dict__["_funding_rate"]  # 恢复类方法（实例上的是 lambda 桩）
    assert e._funding_rate("BTCUSDT") == pytest.approx(0.0002)
    assert e._funding_rate("BTCUSDT") == pytest.approx(0.0002)
    assert calls["n"] == 1  # 60s 缓存命中
    # 缓存过期 + 拉取失败 → 返回过期值不抛错
    e._funding_cache["BTCUSDT"] = (time.time() - 3600, 0.0002)
    cli.fail = True
    assert e._funding_rate("BTCUSDT") == pytest.approx(0.0002)
    # 无缓存且失败 → None
    e2 = _engine(tmp_path)
    del e2.__dict__["_funding_rate"]
    e2._funding_client = cli
    assert e2._funding_rate("ETHUSDT") is None


def test_risk_endpoint(tmp_path):
    e = _engine(tmp_path)
    old_engine = getattr(Handler, "engine", None)
    old_access = getattr(Handler, "access", None)
    Handler.engine = e
    Handler.access = ds.Access(set())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        st, _, b = ds._http(port, "GET", "/api/risk", {"Host": f"127.0.0.1:{port}"})
        assert st == 200
        body = json.loads(b)
        assert body["sim_positions"] and body["manual_positions"]
        assert 'id="riskbody"' not in ds.PAGE and "renderRisk" not in ds.PAGE  # impl 整页：账户风险前端无入口、后端接口保留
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
