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
        assert st == 200 and len(raw) > 40000
        st, headers, gz = ds._http(port, "GET", "/", {**h, "Accept-Encoding": "gzip"})
        assert st == 200 and headers.get("content-encoding") == "gzip"
        assert gz[:2] == b"\x1f\x8b" and len(gz) < len(raw) // 2
        decomp = gzip_mod.decompress(gz)
        assert decomp[:100] == raw[:100] and b"Forest Clock" in decomp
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
    page = ph.PAGE
    assert ".chips{display:flex;gap:8px;overflow-x:auto" in page  # 巨鲸横排胶囊（原型第二版）
    assert "overflow-x:hidden" in page  # 只上下滑
    assert "body{font-size:15px}" in page or "--fs-base:15px" in page
    assert "setInterval(poll,5000)" in page and "_etagCache" in page


def test_refresh_button_icon_component():
    page = ph.PAGE
    # 第三版双菜单：左上总菜单 + 右上页内菜单（···），无 fc-more；下拉横条为唯一刷新入口
    assert 'id="globalMenu"' in page and 'id="pageMenu"' in page and 'aria-label="本页菜单"' in page
    assert "fc-m-refresh" not in page and 'id="arefresh"' not in page and "fc-more" not in page.split("FCUI")[0][-2000:]
    assert "height:3px;width:0" in page and "FCUI.toast" in page  # 第三版横向进度条
    assert "⟳" not in page
    assert "inputmode=\"decimal\"" in page or "inputmode:'decimal'" in page or 'inputmode="decimal"' in page
    assert "confirmDanger" in page and "dangerbtn" in page
    assert "prompt(" not in page and "confirm(" not in page and "alert(" not in page
