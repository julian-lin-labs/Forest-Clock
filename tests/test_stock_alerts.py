"""关注股票急涨急跌 + 整点报告股票 24h 涨跌（功能测试）。"""
from __future__ import annotations

import collections
import time

import pytest

import ui.dashboard_server as ds


class _Rec:
    def __init__(self):
        self.sent = []
    def send(self, *a, **k):
        self.sent.append((a, k))


def _mk_engine(stock_q=None, stock_list=None):
    e = ds.Engine.__new__(ds.Engine)
    e.pbuf = {}
    e.last_alert = {}
    e.stock_q = stock_q or {}
    e._sl = stock_list or []
    e.stock_list = lambda: list(e._sl)
    e.notify = _Rec()
    return e


def test_stock_fast_alert_uses_same_window_and_cooldown():
    """复用 _fast_alert 窗口/冷却；股票 key 与 crypto 隔离，不污染 BTC/ETH。"""
    e = _mk_engine()
    now = time.time()
    # 先铺满 10 分钟窗口的基线
    base = now - ds.ALERT_WINDOW - 5
    e.pbuf["STOCK:NVDA"] = collections.deque([(base, 100.0)])
    e.last_alert.clear()
    # 现价 103 → +3% > 1.5% 阈值 → 应触发
    e._stock_fast_alert("NVDA", 103.0)
    assert len(e.notify.sent) == 1
    a, k = e.notify.sent[0]
    assert "NVDA" in a[0] and "10 分钟" in a[0] and "USD" in a[0]
    # 冷却：立刻再来一次（同方向）不重复发
    e.pbuf["STOCK:NVDA"] = collections.deque([(base, 100.0)])
    e._stock_fast_alert("NVDA", 104.0)
    assert len(e.notify.sent) == 1, "应受 ALERT_COOLDOWN 限制"


def test_stock_key_does_not_collide_with_crypto():
    """股票用 STOCK: 前缀 key，BTC/ETH 的 ALERT_PCT 不会被股票触发。"""
    e = _mk_engine()
    assert "BTCUSDT" not in e.pbuf
    e.pbuf["STOCK:TSLA"] = collections.deque([(time.time() - ds.ALERT_WINDOW - 5, 100.0)])
    e._stock_fast_alert("TSLA", 105.0)
    assert "BTCUSDT" not in e.pbuf


def test_stock_alert_threshold_configurable():
    """阈值 = STOCK_ALERT_PCT（默认1.5）。涨 1%（低于阈值）不触发。"""
    e = _mk_engine()
    base = time.time() - ds.ALERT_WINDOW - 5
    e.pbuf["STOCK:NVDA"] = collections.deque([(base, 100.0)])
    e._stock_fast_alert("NVDA", 101.0)   # +1% < 1.5%
    assert len(e.notify.sent) == 0


def test_crypto_fast_alert_unchanged():
    """BTC/ETH 原有 _fast_alert 行为不变（display/threshold 默认走 crypto 分支）。"""
    e = _mk_engine()
    base = time.time() - ds.ALERT_WINDOW - 5
    e.pbuf["BTCUSDT"] = collections.deque([(base, 50000.0)])
    e._fast_alert("BTCUSDT", 50600.0)   # +1.2% > 1.0(BTC) → 触发
    assert len(e.notify.sent) == 1
    a, k = e.notify.sent[0]
    assert "BTC" in a[0] and "USDT" in a[0]


# ---- 整点报告股票栏 ----

def _digest_with_stocks(stock_list, stock_q):
    e = ds.Engine.__new__(ds.Engine)
    import threading
    e.lock = threading.RLock()
    e.prices = {}
    e.pred = {}
    e.stock_q = stock_q
    e._sl = stock_list
    e.stock_list = lambda: list(e._sl)
    e.pos = {k: {"side": 0, "qty": 0, "entry": 0, "price": 0, "hz": "short", "sym": "BTCUSDT",
                 "realized": 0, "exit_ms": 0, "flat_reason": ""} for k in ds.KEYS}
    e.long_hour = {}
    e.last_alert = {}
    e.status = {"phase": "运行中", "last_cycle": 0, "errors": {}, "health": {}}
    e.news = type("N", (), {"items": [], "highlights": lambda self: []})()
    # watchlist mock：digest() 会遍历 list()，每个条目需有 address/label，并支持 get(addr) 返回有 format_digest 的对象
    class _W:
        def __init__(self, label): self.label = label
        def format_digest(self, zh=True): return f"🐋 {self.label}"
    e.watchlist = type("WL", (), {
        "list": lambda self: [{"address": "0x1", "label": "巨鲸1号"}, {"address": "0x2", "label": "巨鲸2号"}, {"address": "0x3", "label": "巨鲸3号"}],
        "get": lambda self, a: _W({"0x1": "巨鲸1号", "0x2": "巨鲸2号", "0x3": "巨鲸3号"}.get(a, "未知")),
    })()
    e.models = {k: type("M", (), {"st_wf": lambda self: {"n": 0}, "st_live": lambda self: {"n": 0}})() for k in ds.KEYS}
    return e.digest()


def test_digest_lists_only_large_movers():
    """只列出 |涨跌| > 1% 的股票；-1~+1 不显示。"""
    out = _digest_with_stocks(
        ["NVDA", "AAPL", "COKE"],
        {"NVDA": {"price": 120.5, "chg_pct": 2.5},
         "AAPL": {"price": 210.0, "chg_pct": 0.4},    # +0.4% → 不列
         "COKE": {"price": 480.0, "chg_pct": -3.0},   # -3% → 列
         })
    assert "NVDA" in out and "COKE" in out
    assert "AAPL" not in out
    assert "【关注的股票】" in out and "最强 NVDA +2.5%" in out and "最弱 COKE -3.0%" in out  # 第三版：最强/最弱一句


def test_digest_omits_section_when_no_movers():
    out = _digest_with_stocks(["NVDA"], {"NVDA": {"price": 120.5, "chg_pct": 0.2}})
    assert "关注股票 24 小时涨跌" not in out


def test_digest_omits_section_when_no_stocks():
    out = _digest_with_stocks([], {})
    assert "关注股票 24 小时涨跌" not in out
