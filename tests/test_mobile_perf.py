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
    assert ".chips{margin-left:0;width:100%}" in page
    assert "body{font-size:15px}" in page
    assert "table{display:block;overflow-x:auto}" in page
    assert "setInterval(poll,5000)" in page and "_etagCache" in page


def test_refresh_button_icon_component():
    page = ph.PAGE
    # 页眉瘦身：刷新收进 ··· 菜单（FCUI 的 fc-m-refresh），页眉只留 Logo+标题+···
    assert 'class="fc-more" id="moreBtn"' in page and 'aria-label="更多操作"' in page
    assert "fc-m-refresh" in page and "FCUI.init" in page
    assert 'id="refresh"' not in page
    assert "⟳" not in page
    # 告警页刷新仍为图标按钮组件并带旋转加载态样式
    assert ".iconbtn.spinning svg" in page and "fcspin" in page
    assert "M21 12a9 9 0 1 1-2.64-6.36" in page
