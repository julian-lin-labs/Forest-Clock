"""阶段 5 子项 3：美股基本面快照（SEC EDGAR 解析/缓存/端点/前端入口）。"""
from __future__ import annotations

import json
import pathlib
import threading
from http.server import ThreadingHTTPServer

import pytest

import ui.dashboard_server as ds
from ui.dashboard_server import Engine, Handler
from ui.fundamentals import get_fundamentals, parse_snapshot


def _facts():
    def e(val, end, filed, form):
        return {"val": val, "start": "2026-01-01", "end": end, "filed": filed, "form": form, "fy": 2025, "fp": "FY"}
    return {
        "entityName": "Test Corp",
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [
                    e(100, "2024-12-31", "2025-02-01", "10-K"),
                    e(150, "2025-12-31", "2026-02-01", "10-K"),   # 旧标签已停用（见下 Revenues 更新）
                    e(30, "2026-03-31", "2026-05-01", "10-Q"),    # Q1 YTD=单季
                    e(70, "2026-06-30", "2026-08-01", "10-Q"),    # Q2 YTD累计
                    e(110, "2026-09-30", "2026-11-01", "10-Q"),   # Q3 YTD累计 → 单季=110-70=40
                    {"val": 999, "start": "2026-07-01", "end": "2026-09-30", "filed": "2026-11-01", "form": "10-Q", "fy": 2025, "fp": "Q3"},  # 同期末单季条目（去重时必须让位给 YTD 累计条目）
                ]}},
                # 发行方换标签：Revenues 才是最新的年报营收（回归用例：跨概念按 filed 取最新）
                "Revenues": {"units": {"USD": [e(999, "2025-12-31", "2026-03-01", "10-K")]}},
                "NetIncomeLoss": {"units": {"USD": [
                    e(20, "2025-12-31", "2026-02-01", "10-K"),
                    e(15, "2026-06-30", "2026-08-01", "10-Q"),   # H1 累计
                    e(25, "2026-09-30", "2026-11-01", "10-Q"),   # 前三季累计 → 单季=10
                ]}},
                "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": [e(25, "2025-12-31", "2026-02-01", "10-K")]}},
                "EarningsPerShareDiluted": {"units": {"USD/shares": [e(2.0, "2025-12-31", "2026-02-01", "10-K")]}},
            },
            "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
                {"val": 1000, "end": "2026-04-01", "filed": "2026-04-15", "form": "10-Q"}]}}},
        },
    }


def test_parse_snapshot_annual_and_estimates():
    snap = parse_snapshot("TEST", _facts(), price=10.0)
    assert snap["company"] == "Test Corp"
    assert snap["annual"]["revenue"]["value"] == 999  # 跨概念按 filed 取最新（Revenues 标签），非旧标签 150
    assert snap["annual"]["revenue"]["form"] == "10-K"
    assert snap["latest_quarter"]["revenue_quarter"]["value"] == 40  # YTD 相减单季，非累计 110
    assert snap["latest_quarter"]["revenue_quarter"]["basis"] == "single_quarter_ytd_diff"
    assert snap["latest_quarter"]["revenue_quarter"]["ytd_value"] == 110
    assert snap["latest_quarter"]["net_income_quarter"]["value"] == 10
    assert snap["shares_outstanding"]["value"] == 1000
    assert snap["market_cap_est"] == pytest.approx(10000)
    assert snap["pe_est_annual_eps"] == pytest.approx(5.0)
    assert snap["next_earnings"] is None
    assert any("财报日历" in g for g in snap["gaps"])


def test_get_fundamentals_fake_fetcher_and_unknown():
    def fetcher(url):
        if "company_tickers" in url:
            return {"0": {"ticker": "TEST", "cik_str": 123, "title": "Test Corp"}}
        assert "CIK0000000123" in url
        return _facts()

    out = get_fundamentals("TEST", price=10.0, fetcher=fetcher)
    assert out["ok"] is True and out["annual"]["net_income"]["value"] == 20
    assert out["source"].startswith("SEC EDGAR")
    bad = get_fundamentals("NOPE", fetcher=fetcher)
    assert bad["ok"] is False and "SEC ticker" in bad["error"]


def test_engine_cache_and_endpoint(tmp_path, monkeypatch):
    calls = {"n": 0}

    def fake_get(sym, price=None):
        calls["n"] += 1
        return {"symbol": sym, "ok": True, "fetched_at": 1000.0, "source": "fake",
                "annual": {}, "gaps": [], "price_used": price}

    monkeypatch.setattr(ds, "_get_fundamentals", fake_get)
    e = Engine.__new__(Engine)
    e.stock_q = {"NVDA": {"price": 100.0}}
    assert e.stock_fundamentals("NVDA")["ok"] is True
    assert e.stock_fundamentals("NVDA")["ok"] is True
    assert calls["n"] == 1  # 6h 缓存命中

    e.stock_list = lambda: ["NVDA"]
    old_engine = getattr(Handler, "engine", None)
    old_access = getattr(Handler, "access", None)
    Handler.engine = e
    Handler.access = ds.Access(set())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h = {"Host": f"127.0.0.1:{port}"}
        st, _, b = ds._http(port, "GET", "/api/stocks/fundamentals?symbol=NVDA", h)
        assert st == 200 and json.loads(b)["ok"] is True
        st, _, _ = ds._http(port, "GET", "/api/stocks/fundamentals?symbol=TSLA", h)
        assert st == 400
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


def test_frontend_fundamentals_entry():
    # 第九版 impl 整页无股票基本面卡（股票入口收进新闻「关注股」档）；后端接口保留
    assert 'id="p-news"' in ds.PAGE and "关注股" in ds.PAGE
    assert "/api/stocks/fundamentals" in (pathlib.Path(ds.__file__).read_text(encoding="utf-8"))
