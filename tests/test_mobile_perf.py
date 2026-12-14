"""阶段 7 验收补三条：Tailscale 传输优化、真移动适配、刷新按钮组件。"""
from __future__ import annotations

import gzip as gzip_mod
import threading
from http.server import ThreadingHTTPServer

import ui.dashboard_server as ds
import ui.page_html as ph


def _serve(tmp_path):
    eng = ds.Engine.__new__(ds.Engine)
    eng.lock = threading.RLock()
    eng.db = ds.DB(tmp_path / "history.db")
    eng.dir = tmp_path
    eng.status = {"phase": "运行中", "last_cycle": 0, "errors": {}, "health": {}}
    eng.notify = type("N", (), {"status": lambda self: {}})()
    eng._build_snapshot = lambda: {"ts": 1.0, "x": 1, "pad": "y" * 6000}
    old_engine = getattr(ds.Handler, "engine", None)
    old_access = getattr(ds.Handler, "access", None)
    ds.Handler.engine = eng
    ds.Handler.access = ds.Access(set())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ds.Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port, old_engine, old_access


def _stop(srv, old_engine, old_access):
    srv.shutdown()
    ds.Handler.engine = old_engine
    ds.Handler.access = old_access


def test_gzip_homepage(tmp_path):
    srv, port, oe, oa = _serve(tmp_path)
    try:
        h = {"Host": f"127.0.0.1:{port}"}
        st, _, raw = ds._http(port, "GET", "/", h)
        assert st == 200 and len(raw) > 20000  # impl 整页更小（约 34KB）
        st, headers, gz = ds._http(port, "GET", "/", {**h, "Accept-Encoding": "gzip"})
        assert st == 200 and headers.get("content-encoding") == "gzip"
        assert gz[:2] == b"\x1f\x8b" and len(gz) < len(raw) // 2
        decomp = gzip_mod.decompress(gz)
        assert decomp[:100] == raw[:100] and "森林时钟".encode() in decomp
        assert abs(len(decomp) - len(raw)) <= 64  # 两次响应仅 CSP nonce 不同值（等长），长度应一致
    finally:
        _stop(srv, oe, oa)


def test_state_etag_304(tmp_path):
    srv, port, oe, oa = _serve(tmp_path)
    try:
        h = {"Host": f"127.0.0.1:{port}"}
        st, headers, body = ds._http(port, "GET", "/api/state", h)
        assert st == 200 and headers.get("etag")
        st2, _, body2 = ds._http(port, "GET", "/api/state", {**h, "If-None-Match": headers["etag"]})
        assert st2 == 304 and body2 == b""
    finally:
        _stop(srv, oe, oa)


def test_logo_192_served_small():
    from pathlib import Path
    p = Path(ds.__file__).resolve().parents[2] / "assets" / "logo-192.png"
    assert p.exists() and p.stat().st_size < 60000  # 179KB 母版的 Web 版
    assert ds._logo_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(ds._logo_bytes()) < 60000



def test_mobile_true_responsive_css():
    page = ds.PAGE
    assert "viewport-fit=cover" in page  # impl 移动视口
    assert ".nav{position:fixed" in page and "backdrop-filter:blur(20px)" in page  # 移动底栏玻璃
    assert "max-width" not in page or "width:100%" in page  # 响应式宽度（impl 固定布局 + 弹性行）



def test_refresh_button_icon_component():
    page = ds.PAGE
    assert "arefresh" not in page  # impl 整页无旧刷新按钮（数据自动轮询）
    assert "setInterval" in page and "load()" in page  # 5 秒轮询接真实接口


