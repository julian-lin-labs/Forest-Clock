"""块5：股票页返回钮置顶只写「返回」、三页···并入左设置、搜索右上角、仓位页重做、链上地址接口字段不写反。"""
from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import ui.dashboard_server as ds
import ui.page_html as ph


def test_stock_back_on_top_label_only_return():
    page = ph.PAGE
    assert ">返回</button>" in page  # 只写「返回」
    assert 'aria-label="返回比特币"' in page  # 无障碍目标说明（旧结构断言兼容）
    # 返回钮 markup 在盘面卡（stkChips）之前，即页面上方
    assert page.index('id="stkBack"') < page.index('id="stkChips"')
    # 不再把币种卡的子块藏起来留空壳（旧「两条空杠」写法）
    assert "[...el.children].forEach(ch=>{if(ch!==sv)" not in page


def test_topbar_search_right_and_no_dotdot_menu():
    page = ph.PAGE
    assert page.count('class="search"') == 1  # 只有一个搜索钮，且在顶栏（右上角）
    assert '<button class="icon">···</button>' not in page
    assert "openPageMenuImpl" not in page  # 三页 ··· 内容已挪进左设置，旧菜单函数删除
    # 顶栏顺序：搜索钮在标题之后、页面正文之前
    assert page.index('class="search"') < page.index('id="p-market"')


def test_sidebar_four_groups_and_moved_page_menu_items():
    page = ph.PAGE
    for label in ("通知", "巨鲸与链上", "账户", "调试与反馈"):
        assert label in page, label
    # 原三页 ··· 的条目在左设置里仍能找到
    for item in ("图表样式", "预测线", "切换币种", "来源管理", "只看重要", "标记已读", "导出成交"):
        assert item in page, item
    for ep in ("/api/settings/notify", "/api/whale/config", "/api/settings/chain-toggle"):
        assert ep in page, ep  # 开关真接后端


def test_position_page_and_trade_page_structure():
    page = ph.PAGE
    for frag in ('id="tick"', 'id="eqCv"', 'id="tradeBtn"', ">交易</button>", 'id="posBtn"', ">持仓</button>"):
        assert frag in page, frag
    # 软件短/长仓点开详情字段与历史按钮
    for frag in ("初始资金", "买价", "浮盈亏", "历史成交"):
        assert frag in page, frag
    # 交易页：USDT 金额驱动、杠杆滑杆、多空两按钮、费率
    for frag in ("USDT 金额", "手续费率", "'做多'", "'做空'", "type='range'"):
        assert frag in page, frag
    assert "预计手续费" in page


def test_chain_addresses_addr_is_real_address():
    """eth_addrs/btc_addrs 的键是标签、值是真实地址；接口 addr 字段必须是真实地址，
    否则前端开关把标签写进 disabled 集合，_tick 按真实地址查永远不命中（开关假生效）。"""
    stub_chain = SimpleNamespace(
        eth_addrs={"噪音1": "0x" + "a" * 40},
        btc_addrs={"噪音1·B": "bc1qexample"},
        disabled=set(),
        recent=lambda n=50: [],
        pnl_summary=lambda: [],
    )
    old_engine = getattr(ds.Handler, "engine", None)
    old_access = getattr(ds.Handler, "access", None)
    ds.Handler.engine = SimpleNamespace(chain=stub_chain)
    ds.Handler.access = ds.Access(set())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ds.Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        st, _, b = ds._http(port, "GET", "/api/chain", {"Host": f"127.0.0.1:{port}"})
        assert st == 200, st
        d = json.loads(b or b"{}")
        by_label = {a["label"]: a for a in d["addresses"]}
        assert by_label["噪音1"]["addr"] == "0x" + "a" * 40
        assert by_label["噪音1·B"]["addr"] == "bc1qexample"
    finally:
        srv.shutdown()
        if old_engine is None:
            try:
                del ds.Handler.engine
            except AttributeError:
                pass
        else:
            ds.Handler.engine = old_engine
        if old_access is None:
            try:
                del ds.Handler.access
            except AttributeError:
                pass
        else:
            ds.Handler.access = old_access
