"""阶段 7 子项 1：品牌落地与设计 tokens 单一真身守护。"""
from __future__ import annotations

import re
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import ui.dashboard_server as ds
import ui.page_html as ph

ROOT = Path(__file__).resolve().parents[1]


def _luminance(hexcolor: str) -> float:
    h = hexcolor.lstrip("#")
    rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def test_logo_asset_in_repo():
    p = ROOT / "assets" / "logo.png"
    assert p.exists() and p.stat().st_size > 10_000
    assert p.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_tokens_single_source_no_stray_hex():
    page = ph.PAGE
    assert "--brand:#195432" in page and "--brand-soft:#d1e4d4" in page
    assert "--brand-paper:#f1f1ef" in page and "--sp4:14px" in page and "--r-lg:14px" in page
    stripped = re.sub(r":root\{[^}]*\}", ":root{}", page)
    allowed = {ph.DESIGN_TOKENS["light"]["brand"]} | set(ph.DESIGN_TOKENS["js"]["palette"]) | {
        ph.DESIGN_TOKENS["js"][k] for k in ("up", "dn", "acc", "btc", "eth")}
    stray = {c.lower() for c in re.findall(r"#[0-9a-fA-F]{6}\b", stripped)} - {c.lower() for c in allowed}
    assert not stray, f"非 tokens 注入的硬编码色值: {sorted(stray)}"
    assert "__JS_" not in page and "__TOKENS_CSS__" not in page and "__THEME_COLOR__" not in page


def test_brand_contrast_min_45():
    lt = ph.DESIGN_TOKENS["light"]
    for fg_key in ("fg", "mu", "up", "dn", "brand"):
        assert _contrast(lt[fg_key], lt["card"]) >= 4.5, fg_key
        assert _contrast(lt[fg_key], lt["bg"]) >= 4.5, fg_key
    # 选中态：card 色文字压在 brand 深绿上
    assert _contrast(lt["card"], lt["brand"]) >= 4.5
    # 第一验收修复：页眉深绿底上的文字（浅/深两方案）
    for scheme in ("light", "dark"):
        t = ph.DESIGN_TOKENS[scheme]
        assert _contrast(t["hdr-fg"], t["hdr-bg"]) >= 4.5, scheme
        assert _contrast(t["hdr-fg"], t["hdr-grad"]) >= 4.5, scheme
        assert _contrast(t["fg"], t["brand-soft"]) >= 4.5, scheme


def test_svg_nav_icons_no_emoji():
    page = ph.PAGE
    assert "createElementNS" in page and "NAVICONS" in page and "svgIcon" in page
    for emoji in ("📈", "💼", "🚨", "📰", "⚙️"):
        assert emoji not in page, emoji
    assert "--hdr-bg:#195432" in page  # 页眉深绿品牌已上墙（tokens 生成）


def test_header_logo_and_favicon():
    page = ph.PAGE
    assert '<img class="logo" src="/logo.png"' in page
    assert '<link rel="icon" type="image/png" href="/logo.png">' in page
    assert 'aria-label="主导航"' in page and "aria-current" in page
    assert "min-height:44px" in page and ":focus-visible" in page


def test_logo_route_serves_png(tmp_path):
    eng = ds.Engine.__new__(ds.Engine)
    eng.db = ds.DB(tmp_path / "history.db")
    eng.dir = tmp_path
    eng.status = {"phase": "运行中", "last_cycle": 0, "errors": {}, "health": {}}
    eng.notify = type("N", (), {"status": lambda self: {}})()
    old_engine = getattr(ds.Handler, "engine", None)
    old_access = getattr(ds.Handler, "access", None)
    ds.Handler.engine = eng
    ds.Handler.access = ds.Access(set())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ds.Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        st, headers, body = ds._http(port, "GET", "/logo.png", {"Host": f"127.0.0.1:{port}"})
        assert st == 200 and headers.get("content-type") == "image/png"
        assert body[:8] == b"\x89PNG\r\n\x1a\n"
        st2, _, _ = ds._http(port, "GET", "/favicon.ico", {"Host": f"127.0.0.1:{port}"})
        assert st2 == 200
    finally:
        srv.shutdown()
        if old_engine is None:
            ds.Handler.engine = None
        else:
            ds.Handler.engine = old_engine
        if old_access is None:
            ds.Handler.access = None
        else:
            ds.Handler.access = old_access
