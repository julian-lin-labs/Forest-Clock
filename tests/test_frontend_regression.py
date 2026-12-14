"""前端回归（阶段 4 子项 5 并入）：巨鲸列表 edLabel 未定义变量 bug。

根源：page_html.py 中 `edLabel===a.address`——`edLabel` 从未定义（同函数设置的是
`S.whaleEditLabel`），renderWhaleList 渲染第一行即抛 ReferenceError、整表中断。
存量 bug 自阶段 1 拆分以来存在，node --check 语法检查查不出未定义变量。
防线：①裸引用断言；②比较表达式两侧操作数的声明检查（窄口径等价于 no-undef 的高危面）；
③Node 运行时冒烟：构造 4 地址数据真实执行 renderWhaleList 不抛错且行数正确。
"""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess

import pytest

import ui.dashboard_server as ds

_GLOBALS = {
    "document", "window", "console", "Math", "JSON", "Date", "Promise", "Number", "String",
    "Boolean", "Array", "Object", "Symbol", "Error", "parseFloat", "parseInt", "isFinite",
    "isNaN", "setTimeout", "setInterval", "clearTimeout", "clearInterval", "fetch", "location", "scrollY",
    "navigator", "confirm", "prompt", "alert", "encodeURIComponent", "decodeURIComponent",
    "getComputedStyle", "performance", "AbortController", "undefined", "true", "false", "null",
}


def _declared_names(src: str) -> set[str]:
    declared: set[str] = set()
    for m in re.finditer(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)", src):
        declared.add(m.group(1))
    for m in re.finditer(r"\b(?:const|let|var)\s*[\[{]([^\]}]*)[\]}]", src):
        declared.update(re.findall(r"[A-Za-z_$][\w$]*", m.group(1)))
    for m in re.finditer(r"\bfunction\s*\*?\s*([A-Za-z_$][\w$]*)", src):
        declared.add(m.group(1))
    for m in re.finditer(r"\(([^()]*)\)\s*(?:=>|\{)", src):
        declared.update(re.findall(r"[A-Za-z_$][\w$]*", m.group(1)))
    for m in re.finditer(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*=>", src):
        declared.add(m.group(1))
    for m in re.finditer(r"\bcatch\s*\(\s*([A-Za-z_$][\w$]*)", src):
        declared.add(m.group(1))
    for m in re.finditer(r"\bclass\s+([A-Za-z_$][\w$]*)", src):
        declared.add(m.group(1))
    # 逗号续接声明（const a=..., b=...）与 for 循环逗号赋值
    for m in re.finditer(r",\s*([A-Za-z_$][\w$]*)\s*=(?!=)", src):
        declared.add(m.group(1))
    return declared


def test_no_bare_edlabel_reference():
    assert not re.search(r"(?<![\w$.])edLabel\b", ds.PAGE), "edLabel 裸引用复现（应为 S.whaleEditLabel）"
    # 排队项：备注编辑已整体去掉——任何 whaleEditLabel/改备注 残留都应失败
    assert "whaleEditLabel" not in ds.PAGE
    assert "改备注" not in ds.PAGE


def test_comparison_operands_are_declared():
    """两脚本块内比较表达式两侧裸标识符都必须有声明或在全局白名单（窄口径 no-undef）。"""
    for bi, src in enumerate(re.findall(r"<script[^>]*>(.*?)</script>", ds.PAGE, re.S)):
        declared = _declared_names(src) | _GLOBALS
        bad = set()
        for m in re.finditer(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*(?:===|!==|==|!=|>=|<=)", src):
            if m.group(1) not in declared:
                bad.add(m.group(1))
        for m in re.finditer(r"(?:===|!==|==|!=|>=|<=)\s*([A-Za-z_$][\w$]*)", src):
            if m.group(1) not in declared:
                bad.add(m.group(1))
        assert not bad, f"脚本块 {bi} 比较操作数未声明: {sorted(bad)}"


def _extract_function(src: str, name: str) -> str:
    i = src.index(f"function {name}")
    if src[max(0, i - 6):i] == "async ":
        i -= 6  # async function：提取起点须含 async，否则 await 语法错误
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[i:k + 1]
    raise AssertionError(f"函数 {name} 括号不平衡")


@pytest.mark.skipif(shutil.which("node") is None, reason="node 不可用")
def test_impl_page_runtime_smoke(tmp_path):
    """运行时冒烟：impl 整页脚本在 fake fetch/state 下跑通 load()。"""
    src = next(s2 for s2 in re.findall(r"<script[^>]*>(.*?)</script>", ds.PAGE, re.S) if "function load" in s2)
    harness = "\nconst _state={prices:{BTCUSDT:{price:47730.48,chg_pct:1.98},ETHUSDT:{price:1466.18,chg_pct:1.03}},\n preds:{BTC_short:{p:.6,dir:1,calib_hit:.5,calib_n:239,calib_verdict:'unproven'},BTC_long:{p:.5,dir:0,calib_hit:.34,calib_n:408,calib_verdict:'unproven'},ETH_short:{p:.5,dir:0},ETH_long:{p:.5,dir:0}},\n whale:{addrs:[{address:'0x'+'1'*40,label:'巨鲸1号',enabled:true}],snaps:{['0x'+'1'*40]:{ok:true,account_value:1000000,positions:[{coin:'BTC',side:'多',notional:100,upnl:5000,szi:1}]}}},\n myacct:{wallet:{equity:109184.08,pnl:-815.92,pnl_pct:-0.74},futures:{cash:90000,equity:109184,principal:110000,positions:[]},spot:{cash:100,equity:100,principal:100,positions:[]}},\n positions:[{hz:'short',side:1,realized:0,upnl:-3000,sym:'BTCUSDT',qty:.1277,entry:47656}],\n news:{items:[{title:'测试新闻标题',link:'https://x',ts:1700000000,impact:40,src:['CoinDesk'],n:1,tags:['BTC']}],stock_items:[],sources:{}},\n stocks:{q:{NVDA:{price:200,chg_pct:2.5}}},config:{symbols:['BTCUSDT','ETHUSDT']},health:{own_health:{degraded:[]}}};\nconst _els={};\nconst _mk=id=>({id,textContent:'',className:'',style:{},children:[],innerHTML:'',classList:{add(){},remove(){},toggle(){}},appendChild(c){this.children.push(c);return c},append(...c){this.children.push(...c)},remove(){},replaceChildren(...c){this.children=c},querySelector:()=>_mk('q'),querySelectorAll:()=>[],closest:()=>_mk('card'),setAttribute(){},getContext:()=>({setTransform(){},beginPath(){},moveTo(){},lineTo(){},stroke(){},fill(){},fillRect(){},setLineDash(){},closePath(){},arc(){},fillText(){},measureText:()=>({width:10})}),clientWidth:320});\nglobal.document={getElementById:id=>_els[id]||(_els[id]=_mk(id)),querySelectorAll:()=>[],querySelector:()=>_mk('x'),createElement:t=>_mk(t),body:_mk('body'),hidden:false};\nglobal.window={devicePixelRatio:1};global.localStorage={getItem:()=>null,setItem(){}};\nglobal.fetch=async p=>({json:async()=>p.includes('/api/state')?_state:p.includes('calibration')?{last100:{n:100,hit:67}}:p.includes('trades')?{trades:[]}:p.includes('klines')?{bars:[]}:{}});\nglobal.setInterval=()=>0;global.clearInterval=()=>{};\n" + src + "\nsetTimeout(()=>{\n if(!_els['pred']||_els['pred'].textContent.indexOf('偏向看多')<0)throw new Error('pred='+(_els['pred']&&_els['pred'].textContent));\n if(!_els['btc']||_els['btc'].textContent.indexOf('47,730')<0)throw new Error('btc='+(_els['btc']&&_els['btc'].textContent));\n if(!_els['equity']||_els['equity'].textContent.indexOf('109,184')<0)throw new Error('equity='+(_els['equity']&&_els['equity'].textContent));\n console.log('impl page runtime smoke OK');\n},80);\n"
    pf = tmp_path / "impl_smoke.js"
    pf.write_text(harness, encoding="utf-8")
    r = subprocess.run(["node", str(pf)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert "impl page runtime smoke OK" in r.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="node 不可用")
def test_impl_stock_view_click_smoke(tmp_path):
    """实机 bug 回归：点行情页「股票」应在本页切股票视图，不得跳新闻页。"""
    src = next(s2 for s2 in re.findall(r"<script[^>]*>(.*?)</script>", ds.PAGE, re.S) if "function load" in s2)
    harness = """
const _state={prices:{BTCUSDT:{price:47730.48,chg_pct:1.98},ETHUSDT:{price:1466.18,chg_pct:1.03}},
 preds:{BTC_short:{p:.6,dir:1,calib_hit:.5,calib_n:239,calib_verdict:'unproven'},BTC_long:{p:.5,dir:0,calib_hit:.34,calib_n:408,calib_verdict:'unproven'},ETH_short:{p:.5,dir:0},ETH_long:{p:.5,dir:0}},
 whale:{addrs:[],snaps:{}},myacct:{wallet:{equity:1000,pnl:0,pnl_pct:0},futures:{cash:1,equity:1,principal:1,positions:[]},spot:{cash:1,equity:1,principal:1,positions:[]}},
 positions:[],news:{items:[],stock_items:[],sources:{}},
 stocks:{list:['NVDA','META'],q:{NVDA:{price:187.5,chg_pct:2.6,name:'NVIDIA'},META:{price:600,chg_pct:-1.2,name:'Meta'}}},
 config:{symbols:['BTCUSDT','ETHUSDT']},health:{own_health:{degraded:[]}}};
const _els={};const _qs={};let _newsClicked=false;
const _mk=id=>({id,textContent:'',className:'',style:{},children:[],innerHTML:'',value:'',dataset:{},classList:{add(){},remove(){},toggle(){}},appendChild(c){this.children.push(c);return c},append(...c){this.children.push(...c)},remove(){},replaceChildren(...c){this.children=c},addEventListener(){},focus(){},click(){_newsClicked=true},querySelector:s=>_mk(s),querySelectorAll:()=>[],closest:()=>_mk('card'),setAttribute(){},getContext:()=>({setTransform(){},beginPath(){},moveTo(){},lineTo(){},stroke(){},fill(){},fillRect(){},setLineDash(){},closePath(){},arc(){},fillText(){},measureText:()=>({width:10})}),clientWidth:320});
global.document={getElementById:id=>_els[id]||(_els[id]=(id==='stkFund'?(_els['stkFund']||_qs['#stkFund']||(_qs['#stkFund']=_mk('stkFund'))):_mk(id))),querySelectorAll:()=>[],querySelector:sel=>_qs[sel]||(_qs[sel]=_mk(sel)),createElement:t=>_mk(t),body:_mk('body'),hidden:false};
global.window={devicePixelRatio:1};global.localStorage={getItem:()=>null,setItem(){}};
global.fetch=async p=>({json:async()=>{
 if(p.includes('/api/state'))return _state;
 if(p.includes('sklines'))return {bars:[[0,100,101,99,100.5],[1,100.5,102,100,101.5]]};
 if(p.includes('fundamentals'))return {ok:true,symbol:'NVDA',company:'NVIDIA CORP',annual:{revenue:{value:215938000000},net_income:{value:120067000000}},pe_est_annual_eps:25,gaps:[]};
 if(p.includes('calibration'))return {last100:{n:100,hit:67}};
 if(p.includes('trades'))return {trades:[]};
 if(p.includes('klines'))return {bars:[]};
 if(p.includes('sklines'))return {bars:[[0,100,101,99,100.5],[1,100.5,102,100,101.5]]};
 if(p.includes('fundamentals'))return {ok:true,symbol:'NVDA',company:'NVIDIA CORP',annual:{revenue:{value:215938000000},net_income:{value:120067000000}},pe_est_annual_eps:25,gaps:[]};
 return {}}});
global.setInterval=()=>0;global.clearInterval=()=>{};
""" + src + """
setTimeout(()=>{
 const segEl=_qs['#p-market .row .seg'];
 if(!segEl||!segEl.children||segEl.children.length<3)throw new Error('priceSeg buttons missing');
 setTimeout(()=>{try{loadStockFund()}catch(e){}},70);  // 基本面是异步手动加载，桩需单独触发
 segEl.children[2].onclick();
 if(_newsClicked)throw new Error('股票点击跳了新闻页（bug 未修）');
 const sv=_els['stockView'];
 if(!sv||sv.style.display!=='block')throw new Error('stockView 未在本页显示: '+(sv&&sv.style.display));
 setTimeout(()=>{
  if(!_els['stkName']||_els['stkName'].textContent.indexOf('NVDA')<0)throw new Error('stkName='+(_els['stkName']&&_els['stkName'].textContent));
  if(!_els['stkFund']||_els['stkFund'].children.length<1)throw new Error('fundamentals 未渲染');
  console.log('stock view click smoke OK');
 },60);
},80);
"""
    pf = tmp_path / "stock_smoke.js"
    pf.write_text(harness, encoding="utf-8")
    r = subprocess.run(["node", str(pf)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert "stock view click smoke OK" in r.stdout


def test_stock_selector_vertical_and_clean_titles():
    page = ds.PAGE
    assert "flex-direction:column" in page and 'id="stkChips"' in page  # 竖向列表（只上下滑）
    assert "stkChips" in page and "overflow-y:auto" in page  # 列表内部竖滚，不横滚
    src = (pathlib.Path(ds.__file__).parent / "fundamentals.py").read_text(encoding="utf-8")
    assert "next_earnings=null" not in src  # 后端 gaps 源头已清理（不输出英文标识符残留）
