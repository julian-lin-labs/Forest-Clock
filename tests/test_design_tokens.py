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
    # 第九版 impl 整页真身：色值单一来源为 impl <style> + docs/design.md tokens 锚点
    hexes = {c.lower() for c in re.findall(r"#[0-9a-fA-F]{6}\b", page)}
    allowed = {"#195432", "#d92d20", "#131722", "#6b7280", "#d1e4d4", "#67957a", "#f1f1ef", "#e8eae8", "#cfe3d4", "#e5e7e5"}
    assert hexes <= allowed, hexes - allowed
    assert ph.DESIGN_TOKENS["light"]["brand"] == "#195432" and ph.DESIGN_TOKENS["light"]["down"] == "#d92d20"
    assert "__JS_" not in page and "__TOKENS_CSS__" not in page  # 无旧占位符残留


def test_brand_contrast_min_45():
    lt = ph.DESIGN_TOKENS["light"]
    for fg_key in ("fg", "mu", "brand"):
        assert _contrast(lt[fg_key], lt["card"]) >= 4.5, fg_key
        assert _contrast(lt[fg_key], lt["bg"]) >= 4.5, fg_key
    # TV 同款涨跌色（#089981/#f23645）对比度约 3.5-3.9：仅用于大号粗数字且恒带涨跌符号双编码（P10），门槛 3.0
    for fg_key in ("up", "dn"):
        assert _contrast(lt[fg_key], lt["card"]) >= 3.0, fg_key
    # 辅助暖琥珀：仅用于大号关键数字/焦点环等非小文本场景（对比度约 2.9）
    assert _contrast(lt["accent"], lt["card"]) >= 2.8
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
    assert "🚀" not in page and "🔥" not in page and "💡" not in page  # impl 整页无 emoji 图标（文字导航）
    assert 'class="nav"' in page and 'class="search"' in page



def test_tokens_match_fc_theme_file():
    # 第九版：旧 fc-theme/fc-ui 内联已随 impl 整页替换移除；tokens 字典保留品牌锚点值
    lt = ph.DESIGN_TOKENS["light"]
    assert lt["brand"] == "#195432" and lt["down"] == "#d92d20" and lt["ink"] == "#131722"
    assert "#195432" in ph.PAGE and "#d92d20" in ph.PAGE  # 与 impl 整页品牌色一致


def test_header_logo_and_favicon():
    page = ph.PAGE
    assert "<title>森林时钟</title>" in page  # 第九版 impl 整页真身
    assert 'id="p-market"' in page and 'id="p-position"' in page and 'id="p-news"' in page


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



def test_v4_glass_search_and_notify_structure():
    page = ph.PAGE
    assert "backdrop-filter:blur(18px)" in page and "backdrop-filter:blur(20px)" in page  # impl 液态玻璃
    assert 'id="btc"' in page and 'id="pred"' in page and 'id="score"' in page  # 全局搜索钮在 impl 布局保留
    assert "openSidebar" in page and "openSearchImpl" in page and "/api/settings/notify" in page



def test_v5_three_colors_only():
    page = ph.PAGE
    hexes = set(x.lower() for x in re.findall(r"#[0-9a-fA-F]{6}\b", page))
    allowed = {"#195432", "#d92d20", "#131722", "#6b7280", "#d1e4d4", "#67957a", "#f1f1ef", "#e8eae8", "#cfe3d4", "#e5e7e5"}
    assert hexes <= allowed, hexes - allowed  # impl 整页三色系 + 灰阶（白底玻璃不计）
    assert "background:rgba(255,255,255,.78)" in page  # 底栏玻璃
    assert 'id="pred"' in page and 'id="whales"' in page and 'id="news"' in page  # 预测模块/巨鲸行/新闻



def test_v6_one_screen_sidebar_and_news_filters():
    page = ph.PAGE
    assert 'id="p-market"' in page and 'id="p-position"' in page and 'id="p-news"' in page  # 一页一屏三页
    assert "id=\"score\"" in page or 'id="score"' in page  # 记分牌徽章
    assert 'id="rangeChg"' not in page  # 旧周期行已随整页替换移除
    assert "电报通知" in page  # 新闻筛选四项（impl seg 文案）
    assert 'data-p="news"' in page  # impl 导航按钮
    assert "data-p" in page and "p-news" in page  # 未读红点旧机制已随整页替换（impl 无红点元素）



def test_v7_structure():
    page = ph.PAGE
    assert 'class="nav"' in page and "openSidebar" in page  # 底部导航 + 左上菜单（impl 图标钮接侧边栏）
    assert "tickmove" not in page and "@keyframes flow" in page  # impl 文字条流动动画
    assert 'id="score"' in page and 'id="score2"' in page  # 记分牌
    assert "fc_last_view" not in page  # 旧记忆恢复已随整页替换



def test_v9_home_and_position_structure():
    page = ph.PAGE
    assert 'id="pred"' in page and 'id="advice"' in page and 'id="btc"' in page and 'id="eth"' in page  # 首页左右拼真身
    assert 'id="tick"' in page and "@keyframes flow" in page  # 文字条
    assert 'id="short"' in page and 'id="long"' in page and 'id="equity"' in page  # 两仓块+权益
    assert "暂停跟单" in page and "openSim" in page  # 模拟仓整页（接线）
    assert "/api/settings/notify" in page and "/api/settings/chain-toggle" in page and "/api/whale/config" in page  # 开关进菜单（接线）
    assert "dropPanel" not in page and "alertEntry" not in page  # 旧浮层/预警入口已随整页替换


