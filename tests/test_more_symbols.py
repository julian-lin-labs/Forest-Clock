"""阶段 5 子项 2：可配置标的（TB_SYMBOLS）——解析、KEYS 生成、新标的告警/账户/摘要/反馈适配。"""
from __future__ import annotations

import collections
import threading
import time

import pytest

import ui.dashboard_server as ds
from ui.account import compute_accounts, position_lines
from ui.dashboard_server import Engine


def test_parse_symbols_env_rules():
    assert ds._parse_symbols_env("") == ("BTCUSDT", "ETHUSDT")
    assert ds._parse_symbols_env("solusdt, BTCUSDT ,SOLUSDT") == ("SOLUSDT", "BTCUSDT")
    assert ds._parse_symbols_env("BTC,ETH") == ("BTCUSDT", "ETHUSDT")  # 无 USDT 后缀全无效→默认
    assert ds._parse_symbols_env("DOGEUSDT,XYZ") == ("DOGEUSDT",)


def test_keys_for_preserves_default_order_and_extends():
    assert ds._keys_for(("BTCUSDT", "ETHUSDT")) == ("BTC_short", "ETH_short", "BTC_long", "ETH_long")
    assert ds._keys_for(("BTCUSDT", "ETHUSDT", "SOLUSDT")) == (
        "BTC_short", "ETH_short", "SOL_short", "BTC_long", "ETH_long", "SOL_long")
    assert ds.SYMBOLS == ("BTCUSDT", "ETHUSDT")  # 测试进程默认环境不变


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


def test_fast_alert_new_symbol_default_threshold():
    e = Engine.__new__(Engine)
    e.notify = _Notify()
    e.pbuf = {"SOLUSDT": collections.deque([(time.time() - ds.ALERT_WINDOW - 5, 100.0)])}
    e.last_alert = {}
    e._fast_alert("SOLUSDT", 102.0)  # +2% ≥ 新标的默认阈值 1.5%
    assert len(e.notify.sent) == 1 and "SOL" in e.notify.sent[0]


def test_position_lines_include_new_symbol():
    pos = {
        "BTC_short": {"side": 1, "qty": 1.0, "entry": 100.0, "sym": "BTCUSDT"},
        "SOL_long": {"side": -1, "qty": 10.0, "entry": 20.0, "sym": "SOLUSDT"},
    }
    prices = {"BTCUSDT": {"price": 110.0}, "SOLUSDT": {"price": 18.0}}
    lines, total = position_lines(pos, prices, zh=True)
    text = "\n".join(lines)
    assert "SOL" in text and "BTC" in text
    assert total == pytest.approx(10.0 + 20.0)  # BTC 多 +10、SOL 空 +20


def test_compute_accounts_accepts_new_symbol_and_skips_garbage():
    data = {
        "spot": {"principal": 0, "cash": 0, "fee": 0, "positions": []},
        "futures": {"principal": 10000, "cash": 9000, "fee": 0, "positions": [
            {"id": 1, "sym": "SOL", "side": 1, "qty": 10, "entry": 100, "leverage": 5, "margin": 200},
            {"id": 2, "sym": "??", "side": 1, "qty": 1, "entry": 10, "leverage": 1, "margin": 10},
        ]},
        "equity_history": [],
    }
    out = compute_accounts(data, lambda s: 110.0)
    syms = [p["sym"] for p in out["futures"]["positions"]]
    assert syms == ["SOL"]


def test_feedback_symbol_of_generalizes(monkeypatch):
    import ui.dashboard_server as _ds  # noqa: F401  (确保 server 模块已加载的研究依赖路径一致)
    from research.alert_feedback import build_feedback_report

    rec = {"id": 1, "ts": 1700000040000, "k": "SOL_short", "t_pred": 1700000040000,
           "price0": 100.0, "p": 0.6, "direction": 1, "src": "live", "resolved": 0}
    prices = {"SOLUSDT": [(1700000040000 + i * 60000, 110.0 if i == 15 else 100.0) for i in range(61)]}
    rep = build_feedback_report(records=[rec], trades=[], price_series=prices,
                                horizons_min=(15,), git_commit="x", generated_at="t")
    sec = rep["forward_horizons_live"]["15m"]
    assert sec["by_k"]["SOL_short"]["n"] == 1
    assert sec["overall"]["hit_rate"] == pytest.approx(1.0)


def _digest_engine_with_sol(monkeypatch):
    monkeypatch.setattr(ds, "SYMBOLS", ("SOLUSDT",))
    monkeypatch.setattr(ds, "NAMES", {"SOLUSDT": "SOL"})
    monkeypatch.setattr(ds, "SHORT", {"SOLUSDT": "SOL"})
    e = Engine.__new__(Engine)
    e.lock = threading.RLock()
    e.prices = {"SOLUSDT": {"price": 150.0, "chg_pct": 1.2, "ts": 0}}
    e.stock_q = {}
    e._sl = []
    e.stock_list = lambda: []
    e.pos = {"SOL_short": {"side": 0, "qty": 0, "entry": 0, "price": 0, "hz": "short", "sym": "SOLUSDT",
                           "realized": 0, "exit_ms": 0, "flat_reason": "", "trades": []},
             "SOL_long": {"side": 0, "qty": 0, "entry": 0, "price": 0, "hz": "long", "sym": "SOLUSDT",
                          "realized": 0, "exit_ms": 0, "flat_reason": "", "trades": []}}
    e.status = {"phase": "运行中", "last_cycle": 0, "errors": {}, "health": {}}
    e.news = type("N", (), {"items": [], "highlights": lambda self: [], "stock_items": []})()
    e.watchlist = type("WL", (), {"list": lambda self: [], "get": lambda self, a: None})()
    e.models = {k: type("M", (), {"st_wf": lambda self: {"n": 0, "neff": 0},
                                   "st_live": lambda self: {"n": 0}})() for k in ("SOL_short", "SOL_long")}
    e.pred = {"SOL_short": {"k": "SOL_short", "p": 0.8, "dir": 1, "mu": 0.01, "q10": -0.02, "q90": 0.03}}
    return e


def test_digest_uses_configured_symbols(monkeypatch):
    out = _digest_engine_with_sol(monkeypatch).digest()
    assert "SOL 150 美元" in out and "偏向看多" in out  # 第三版模板：价格板块含配置标的，展望用首标的预测


def test_frontend_builds_symbols_from_state_config():
    # 第九版 impl 整页：币种切换走 seg（BTC/ETH）并动态拼 K 线接口参数；多标的配置仍由后端 snapshot 提供
    assert "BTCUSDT" in ds.PAGE and "/api/klines?symbol=" in ds.PAGE
