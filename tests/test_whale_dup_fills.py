"""块2 回归：巨鲸台账重复落盘（同一笔成交被反复检测）与前端页面结构。

真 bug（2026-12-13）：reported「电报通知停 8:50 不更新」。实际是同一笔「巨鲸3号 平仓 SOL」
       在 02:23–04:06 期间每 20~47 秒落盘并推送一次（台账 219 行去重后仅 15 笔），
       用户侧表现为同一句话刷屏、后续真实事件被埋。根因两层：
       ① whale._detect_change 事件 ts 用 time.time()/开仓时间，接口抖动重算就变新时间戳；
       ② 去重键含秒级时间戳，_whale_last_flush 也用事件时间，窗口判定恒为「已满」→ 每笔立即单发。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import ui.dashboard_server as ds

ADDR = "0xf517639a8872e756ac98d3c65507d2ebc25cc032"


def _stub_engine(tmp_path: Path):
    e = ds.Engine.__new__(ds.Engine)
    e.dir = str(tmp_path)
    (tmp_path / "notify_settings.json").write_text(json.dumps(
        {"tg": True, "email": True, "hourly": True, "dnd_start": "00:00", "dnd_end": "00:00"}), encoding="utf-8")
    sent, emails = [], []
    e.notify = SimpleNamespace(send=lambda text, **kw: sent.append((text, kw)),
                               _email_allowed_now=lambda *a, **k: True)
    e.sent, e.emails = sent, emails
    e._send_email = lambda text, subject="": (emails.append(text), True)[1]
    e._recorded = []
    e._record_alert_event = lambda *a, **k: e._recorded.append((a, k))
    e.alert_controls_store = ds.JsonStore(tmp_path / "alert_controls.json", {})
    e.watchlist = SimpleNamespace(
        list=lambda: [{"address": ADDR, "label": "巨鲸3号"}],
        get=lambda a: SimpleNamespace(notify_tg=True, notify_email=True,
                                      get_snapshot=lambda: {"ok": True, "positions": []}))
    return e


def _close_event(ts):
    """同一笔平仓成交，只有 ts 每次检测不同（模拟接口抖动导致的时间漂移）。"""
    return {"kind": "平仓", "coin": "SOL", "side": "-", "label": "巨鲸3号", "address": ADDR,
            "szi": 0.0, "prev_szi": 3580.56, "delta_szi": -3580.56, "entry_px": 57.336,
            "prev_entry_px": 60.0, "close_px": 57.336, "pnl_est": 1682.86, "pnl_basis": "fills_close",
            "delta_usd": 205_000.0, "upnl": 0.0, "ts": ts, "trade_ms": int(ts * 1000)}


def test_same_fill_detected_repeatedly_is_deduped(tmp_path, monkeypatch):
    """同一笔成交被反复检测（时间戳漂移）：只入缓冲一次，不会刷屏。"""
    monkeypatch.setattr(ds, "WHALE_BATCH_WINDOW_SEC", 60)
    e = _stub_engine(tmp_path)
    fixed_ms = 1_797_120_000_000  # 真实成交时间不变
    for i in range(5):
        ev = _close_event(time.time() + i)   # ts 每轮都变
        ev["trade_ms"] = fixed_ms            # 但真实成交时间是同一个
        e._on_whale_event(ev)
    buf = e._whale_buf()[ADDR]
    assert len(buf) == 1, f"同一笔成交被当成 {len(buf)} 笔"


def test_hist_dedup_blocks_duplicate_ledger_rows(tmp_path):
    """台账去重：同一笔成交（同地址/动作/币种/方向/数量/价格/盈亏）2 小时内只记一行。"""
    e = _stub_engine(tmp_path)
    ev = _close_event(1_700_000_000)
    for _ in range(4):
        e._hist_record_event(ev, ADDR)
    hist = e._whale_history()
    rows = hist.db.execute("SELECT count(*) FROM whale_event").fetchone()[0]
    assert rows == 1


def test_flush_uses_local_clock_not_event_time(tmp_path, monkeypatch):
    """冲刷时刻用本机时间：事件成交时间很旧也不能让下一次事件被误判为「窗口已满」。"""
    monkeypatch.setattr(ds, "WHALE_BATCH_WINDOW_SEC", 1800)
    e = _stub_engine(tmp_path)
    old = _close_event(1_700_000_000)  # 2023 年的成交时间
    e._on_whale_event(old)
    e._flush_whale_batch(ADDR)
    _last = e._whale_last_flush_of(ADDR)
    assert abs(_last - time.time()) < 30, "冲刷时刻被写成了事件成交时间"


def test_page_html_block2_structures():
    """页面结构：K 线带当前币种标识、股票视图有返回入口、新闻分段已合并加密货币。"""
    import ui.page_html as ph
    page = ph.PAGE
    assert "id='klName'" in page or 'id="klName"' in page or "klName" in page
    assert "stkBack" in page and "返回比特币" in page
    assert "['CRYPTO','加密货币']" in page
    assert "['BTC','比特币'],['ETH','以太坊'],['STOCK','关注股']" not in page
    assert "_klSeq" in page  # 切币种丢弃过期响应
