"""前端回归（阶段 4 子项 5 并入）：巨鲸列表 edLabel 未定义变量 bug。

根源：page_html.py 中 `edLabel===a.address`——`edLabel` 从未定义（同函数设置的是
`S.whaleEditLabel`），renderWhaleList 渲染第一行即抛 ReferenceError、整表中断。
存量 bug 自阶段 1 拆分以来存在，node --check 语法检查查不出未定义变量。
防线：①裸引用断言；②比较表达式两侧操作数的声明检查（窄口径等价于 no-undef 的高危面）；
③Node 运行时冒烟：构造 4 地址数据真实执行 renderWhaleList 不抛错且行数正确。
"""
from __future__ import annotations

import re
import shutil
import subprocess

import pytest

import ui.dashboard_server as ds

_GLOBALS = {
    "document", "window", "console", "Math", "JSON", "Date", "Promise", "Number", "String",
    "Boolean", "Array", "Object", "Symbol", "Error", "parseFloat", "parseInt", "isFinite",
    "isNaN", "setTimeout", "setInterval", "clearTimeout", "clearInterval", "fetch", "location",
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
def test_render_whale_list_smoke(tmp_path):
    """运行时冒烟：4 个地址（普通态 + 门槛编辑态）跑 renderWhaleList 不抛 ReferenceError。"""
    src = re.findall(r"<script[^>]*>(.*?)</script>", ds.PAGE, re.S)[1]
    fn = _extract_function(src, "renderWhaleList")
    harness = """
const rowsBox={children:[],replaceChildren(...r){this.children=r}};
const $=()=>rowsBox;
const h=(t,a={},...c)=>({t,c});
const fmt=(x,d=2)=>x==null?'—':Number(x).toFixed(d);
const cls=v=>v>=0?'up':'dn';
const watchWhaleCfg=()=>{}, watchWhaleRemove=()=>{}, renderWhaleAddr=()=>{};
const S={whaleSel:null,whaleEdit:null,state:{whale:{addrs:[
 {address:'0x'+'1'*40,label:'巨鲸1号',move_threshold_usd:10000,notify_tg:true,notify_email:false,digest:true},
 {address:'0x'+'2'*40,label:'巨鲸2号',move_threshold_usd:20000,notify_tg:true,notify_email:true,digest:true},
 {address:'0x'+'3'*40,label:'巨鲸3号',move_threshold_usd:30000,notify_tg:false,notify_email:false,digest:false},
 {address:'0x'+'4'*40,label:'测试鲸',move_threshold_usd:50000,notify_tg:true,notify_email:true,digest:true}],
 pnl:{}}}};
""" + fn + """
S.whaleEdit='0x'+'2'*40; renderWhaleList();
if(rowsBox.children.length!==5)throw new Error('rows='+rowsBox.children.length);
console.log('renderWhaleList OK rows='+rowsBox.children.length);
S.whaleEdit=null; rowsBox.children=[]; renderWhaleList();
if(rowsBox.children.length!==5)throw new Error('rows2='+rowsBox.children.length);
console.log('renderWhaleList2 OK rows='+rowsBox.children.length);
"""
    p = tmp_path / "whale_smoke.js"
    p.write_text(harness, encoding="utf-8")
    r = subprocess.run(["node", str(p)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "OK rows=5" in r.stdout
