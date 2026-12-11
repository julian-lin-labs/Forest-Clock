"""子项 5：线程生命周期统一管理（stop_flag→Event、stop/stop_all/stop join、shutdown 统一停机）。"""
from __future__ import annotations

import time

import pytest

from ui.chainwatch import ChainWatch
from ui.dashboard_server import Engine
from ui.notifier import Notifier
from ui.whale import HyperliquidWhale, WhaleWatchlist


class _StubLogger:
    def info(self, *a, **k):
        pass


def _eng() -> Engine:
    e = Engine.__new__(Engine)
    e._stop = __import__("threading").Event()
    e._thread_registry = []
    e._thread_started = {}
    e.status = {"phase": "运行中", "last_cycle": 0, "errors": {}, "health": {}}
    e.health_timeouts = {"chainwatch": 180, "whale": 180}
    e.chain = type("C", (), {"stop": lambda self: None, "start": lambda self: None})()
    e.watchlist = type("W", (), {"stop_all": lambda self: None})()
    e.notify = type("N", (), {"stop": lambda self: None})()
    return e


def test_stop_flag_property_sets_and_reads_event():
    """stop_flag 仍是循环条件：set 后读到 True，clear 后读到 False。"""
    e = _eng()
    assert e.stop_flag is False
    e.stop_flag = True
    assert e._stop.is_set()
    assert e.stop_flag is True
    e.request_stop()
    assert e.stop_flag is True
    # setter clear
    e.stop_flag = False
    assert e.stop_flag is False


def test_thread_status_states():
    """thread_status 报告 RUNNING / STOP_REQUESTED / STOPPED。"""
    e = _eng()
    import threading

    ev = threading.Event()
    t = threading.Event().wait and threading.Thread(target=lambda: None, daemon=True)
    t.start()
    e._thread_registry.append(("worker", t, ev))
    e._thread_started["worker"] = time.time()
    s = e.thread_status()
    assert s["stop_requested"] is False
    assert s["count"] == 1
    assert s["threads"][0]["name"] == "worker"
    assert s["threads"][0]["state"] in ("RUNNING", "STOPPED")  # 线程可能极快结束

    e.request_stop()
    s = e.thread_status()
    assert s["stop_requested"] is True
    assert s["threads"][0]["state"] in ("STOP_REQUESTED", "STOPPED")


def test_shutdown_sets_stop_and_joins():
    """shutdown 置 stop、join registry 内线程（超时上限保护不悬挂）。"""
    e = _eng()
    import threading

    ev = threading.Event()
    def _loop():
        while not ev.is_set():
            time.sleep(0.01)
    t = threading.Thread(target=_loop, daemon=True)
    t.start()
    e._thread_registry.append(("l", t, ev))
    t0 = time.time()
    e.shutdown(join_timeout=1.0)
    elapsed = time.time() - t0
    assert e._stop.is_set()
    assert elapsed < 2.0, f"shutdown 不应悬挂太久：{elapsed:.2f}s"
    assert not t.is_alive(), "shutdown 应 join 掉循环线程"


def test_whale_stop_joins_thread():
    """HyperliquidWhale.stop() 应停止并 join 采集线程。"""
    w = HyperliquidWhale(address="0xdeadbeef", poll_sec=60)
    # 直接起 run 线程，让 _tick 立刻失败（网络 mock 不必，_fetch 会抛，run 内部吞掉）
    t = w.start()
    time.sleep(0.1)
    w.stop(join_timeout=1.5)
    assert not t.is_alive(), "whale 线程应在 stop 后退出"
    assert w.thread_alive is False


def test_chainwatch_stop_closes_db(monkeypatch):
    """ChainWatch.stop() 停止线程并关闭 SQLite 连接（mock 网络避免阻塞）。"""
    import tempfile, os
    import ui.chainwatch as cw
    monkeypatch.setattr(cw, "_get_json", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("mock down")))
    path = os.path.join(tempfile.mkdtemp(), "chain.db")
    c = ChainWatch(eth_addrs={"t": "0x0"}, btc_addrs={}, db_path=path, poll_sec=0.05)
    t = c.start()
    time.sleep(0.15)
    c.stop(join_timeout=2.0)
    assert not t.is_alive(), "chainwatch 线程应在 stop 后退出"
    assert c.thread_alive is False
    # db 已 close：再 execute 应报 ProgrammingError
    with pytest.raises(Exception):
        c._db.execute("SELECT 1")


def test_watchlist_stop_all_clears():
    """WhaleWatchlist.stop_all() 停止各 whale 线程并清空字典（带轮询等待避免时序敏感）。"""
    import tempfile, os
    path = os.path.join(tempfile.mkdtemp(), "wl.json")
    wl = WhaleWatchlist(path=path)
    w = HyperliquidWhale(address="0xfeed", poll_sec=60)
    wl.whales["0xfeed"] = w
    t = w.start()
    deadline = time.time() + 1.0
    while not w.thread_alive and time.time() < deadline:
        time.sleep(0.01)
    wl.stop_all()
    assert wl.whales == {}
    deadline = time.time() + 2.0
    while t.is_alive() and time.time() < deadline:
        time.sleep(0.01)
    assert not t.is_alive(), "whale 线程应在 stop_all 后退出"


def test_notifier_stop_joins_workers():
    """Notifier.stop() 停止 telegram/email worker 线程。"""
    # 构造无网络配置的 Notifier（token 空 → enabled False → 不起线程，但 _stop/_threads 在）
    n = Notifier.__new__(Notifier)
    import queue as q
    n.q, n.wq, n.eq = q.Queue(), q.Queue(), q.Queue()
    n.token = n.chat = ""
    n.weixin_target = ""
    n.email_ok = False
    n._stop = __import__("threading").Event()
    n._threads = []
    # 手动起一个 worker 模拟阻塞
    import threading
    t = threading.Thread(target=n._worker, daemon=True)
    n._threads.append(t)
    t.start()
    time.sleep(0.1)
    n.stop(join_timeout=1.5)
    assert not t.is_alive(), "worker 应在 stop 后退出"
    assert n.threads_alive == 0
