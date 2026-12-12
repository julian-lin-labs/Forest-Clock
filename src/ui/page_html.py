"""看板前端页面（阶段 1 拆分 1.4a：从 dashboard_server.py 的 PAGE 原样抽取，内容不变）。

设计 tokens 单一真身（阶段 7 子项 1）：配色/字体/间距/圆角全部在本模块
DESIGN_TOKENS 定义，构建 PAGE 时生成 :root CSS 变量并替换 JS 图表色占位符，
页面其余部分只引用 var(--token) / 占位符，禁止散落硬编码颜色（回归测试守护）。
品牌色采样自定版 Logo（assets/logo.png）：深绿 #195432、浅绿 #d1e4d4、
纸面 #f1f1ef；规范见 docs/design.md。
"""
from __future__ import annotations

from pathlib import Path

DESIGN_TOKENS = {
    # 数值按智空脚本 1（design/fc-theme.css，TradingView 手机版方向）落地；
    # 旧名（fg/mu/bd/down/sh）保留为同值别名供既有组件引用，新名（ink/line/paper/accent/shadow）并存。
    "light": {"bg": "#f7f7f5", "card": "#ffffff", "fg": "#131722", "mu": "#6a6d78", "bd": "#e6e7ea",
              "up": "#089981", "dn": "#f23645", "ac": "#c98a2d", "tag": "#f0f3fa",
              "brand": "#195432", "brand-mid": "#67957a", "brand-soft": "#d1e4d4", "brand-paper": "#f7f7f5",
              "hdr-bg": "#f7f7f5", "hdr-grad": "#f7f7f5", "hdr-fg": "#131722",
              "warn-bg": "#fdf3d7", "warn-fg": "#6b5200", "warn-bd": "#e6cf8a",
              "accent": "#c98a2d", "ink": "#131722", "ink-2": "#6a6d78", "line": "#e6e7ea",
              "paper": "#f7f7f5", "down": "#f23645", "seg-bg": "#f0f3fa", "tab-bg": "rgba(255,255,255,.94)",
              "amber-bg": "#f7ead2", "on-brand": "#ffffff",
              "sh": "0 1px 2px rgba(19,23,34,.06),0 4px 16px rgba(19,23,34,.06)",
              "shadow": "0 1px 2px rgba(19,23,34,.06),0 4px 16px rgba(19,23,34,.06)"},
    "dark": {"bg": "#131722", "card": "#1e2230", "fg": "#dfe3ea", "mu": "#9aa0ad", "bd": "#2b303d",
             "up": "#089981", "dn": "#f23645", "ac": "#e0a63f", "tag": "#232838",
             "brand": "#195432", "brand-mid": "#67957a", "brand-soft": "#234534", "brand-paper": "#f7f7f5",
             "hdr-bg": "#131722", "hdr-grad": "#131722", "hdr-fg": "#dfe3ea",
             "warn-bg": "#2a2410", "warn-fg": "#e8cf7a", "warn-bd": "#4a3f17",
             "accent": "#e0a63f", "ink": "#dfe3ea", "ink-2": "#9aa0ad", "line": "#2b303d",
             "paper": "#131722", "down": "#f23645", "seg-bg": "#232838", "tab-bg": "rgba(30,34,48,.94)",
             "amber-bg": "#3a2c14", "on-brand": "#ffffff",
             "sh": "0 1px 2px rgba(0,0,0,.3),0 4px 16px rgba(0,0,0,.3)",
             "shadow": "0 1px 2px rgba(0,0,0,.3),0 4px 16px rgba(0,0,0,.3)"},
    "space": {"sp1": "4px", "sp2": "8px", "sp3": "12px", "sp4": "16px", "sp5": "20px"},
    "radius": {"r-xs": "4px", "r-sm": "8px", "r-md": "12px", "r-lg": "16px", "r-card": "16px", "r-pill": "999px"},
    "font": {"font-ui": '-apple-system,"PingFang SC","Microsoft YaHei",sans-serif',
             "font": '-apple-system,"PingFang SC","Microsoft YaHei",sans-serif',
             "fs-xs": "12px", "fs-sm": "12.5px", "fs-base": "15px", "fs-lg": "16px", "fs-title": "17px",
             "fs-xl": "26px", "fs-price": "44px"},
    "js": {"up": "#089981", "dn": "#f23645", "acc": "#c98a2d", "btc": "#f7931a", "eth": "#627eea",
           "palette": ["#7c4dff", "#00acc1", "#fb8c00", "#43a047", "#8e24aa", "#3949ab", "#00897b", "#c0ca33"]},
}


def _tokens_css() -> str:
    def _vars(d: dict) -> str:
        return "".join(f"--{k}:{v};" for k, v in d.items())

    extra = {**DESIGN_TOKENS["space"], **DESIGN_TOKENS["radius"], **DESIGN_TOKENS["font"]}
    return (f":root{{{_vars({**DESIGN_TOKENS['light'], **extra})}}}\n"
            f"@media(prefers-color-scheme:dark){{:root{{{_vars({**DESIGN_TOKENS['dark'], **extra})}}}}}")


def _build_page() -> str:
    page = _PAGE_TEMPLATE.replace("__TOKENS_CSS__", _tokens_css())
    page = page.replace("__THEME_COLOR__", DESIGN_TOKENS["light"]["brand"])
    js = DESIGN_TOKENS["js"]
    for k in ("up", "dn", "acc", "btc", "eth"):
        page = page.replace(f"__JS_{k.upper()}__", js[k])
    page = page.replace("__JS_PALETTE__", "[" + ",".join(repr(c) for c in js["palette"]) + "]")
    # 智空脚本 2（design/fc-ui.js）内联进页面：···菜单/设置面板/下拉刷新真身文件，改脚本即改页面
    try:
        _fcui = (Path(__file__).resolve().parents[2] / "design" / "fc-ui.js").read_text(encoding="utf-8")
    except OSError:
        _fcui = ""
    page = page.replace("__FCUI_JS__", _fcui)
    return page


_PAGE_TEMPLATE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>森林时钟 模拟盘</title>
<meta name="theme-color" content="__THEME_COLOR__"><meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-title" content="Forest Clock">
<meta name="apple-mobile-web-app-status-bar-style" content="default"><link rel="manifest" href="/manifest.webmanifest"><link rel="apple-touch-icon" href="/logo.png">
<link rel="icon" type="image/png" href="/logo.png">
<style>
__TOKENS_CSS__
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--paper);color:var(--fg);font:var(--fs-base)/1.5 var(--font);padding-bottom:96px;overflow-x:hidden}
.price,.stats b,td,.kv{font-variant-numeric:tabular-nums}
.up{color:var(--up)}.dn{color:var(--dn)}.mu{color:var(--mu)}b{font-weight:600}
.hdr{position:sticky;top:0;z-index:20;background:var(--hdr-bg);backdrop-filter:blur(8px);border-bottom:1px solid var(--line);padding:10px 16px;display:flex;align-items:center;gap:10px;flex-wrap:wrap;color:var(--hdr-fg)}
.brand{display:inline-flex;align-items:center;gap:var(--sp2);font-weight:600;font-size:var(--fs-title);color:var(--hdr-fg)}.logo{width:32px;height:32px;border-radius:var(--r-sm);object-fit:cover;background:var(--brand-paper)}.nav{display:flex;gap:4px}.nav a{padding:6px 12px;border-radius:var(--r-sm);color:var(--ink-2);text-decoration:none;font-weight:600}.nav a.on{background:var(--brand-soft);color:var(--brand)}
.morewrap{position:relative;margin-left:auto}.fc-more{min-width:44px;min-height:44px;border:0;border-radius:50%;background:transparent;font-size:20px;letter-spacing:2px;cursor:pointer;color:var(--hdr-fg);line-height:1}
.chips{display:flex;gap:8px;overflow-x:auto;padding:4px 0 8px;scrollbar-width:none}.chips::-webkit-scrollbar{display:none}.wchip{flex:none;border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:var(--r-pill);padding:9px 16px;font-size:14px;cursor:pointer;min-height:44px}.wchip[aria-selected="true"]{background:var(--brand);color:var(--on-brand);border-color:var(--brand);font-weight:600}
.pos{border:1px solid var(--line);border-radius:var(--r-md);padding:12px;margin-top:10px}.pos .top{display:flex;justify-content:space-between;font-weight:600;gap:8px;flex-wrap:wrap}
.badge{display:inline-block;padding:2px 8px;border-radius:var(--r-pill);background:var(--brand-soft);color:var(--brand);font-size:12px}.badge.amber{background:var(--amber-bg);color:var(--accent)}
.expand{width:100%;border:0;background:none;padding:12px;color:var(--brand);font-size:14px;cursor:pointer;min-height:44px}
details{margin-top:8px}summary{color:var(--mu);font-size:13px;cursor:pointer;padding:8px 0;min-height:44px}
.stats b{font-size:17px}
.chip{font-size:var(--fs-xs);padding:2px 9px;border-radius:var(--r-pill);background:var(--tag);color:var(--mu);white-space:nowrap}.chip.ok{color:var(--up)}.chip.bad{color:var(--dn)}
.wrap{max-width:1180px;margin:0 auto;padding:var(--sp4)}
.card{background:var(--card);border:0;border-radius:var(--r-card);padding:var(--sp4);margin-bottom:var(--sp5);box-shadow:var(--shadow)}
.card h2{font-size:13px;margin:0 0 8px;display:flex;align-items:center;gap:8px;color:var(--ink-2);font-weight:500}
.seg{display:inline-flex;gap:3px;flex-wrap:wrap;background:var(--seg-bg);border-radius:var(--r-pill);padding:3px}.seg button{border:0;background:transparent;color:var(--mu);border-radius:var(--r-pill);padding:8px 12px;cursor:pointer;font-size:14px;min-height:40px}.seg button.on{background:var(--card);color:var(--fg);font-weight:600;box-shadow:0 1px 4px rgba(19,23,34,.12)}
.price{font-size:var(--fs-price);font-weight:700;letter-spacing:-.5px;line-height:1.1}.sub{font-size:var(--fs-sm);color:var(--mu)}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:10px 0}.sp{flex:1}
canvas{width:100%;height:380px;display:block;touch-action:pan-y}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(92px,1fr));gap:2px;margin-top:6px}.stats div{padding:7px 4px;text-align:center}.stats b{display:block}
.two{display:grid;grid-template-columns:1fr 1fr;gap:var(--sp4)}.three{display:grid;grid-template-columns:1.2fr 1fr;gap:var(--sp4)}
.pc .bd{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}.pc .big{font-size:var(--fs-xl);font-weight:800}.pc .lab{font-size:13px;color:var(--mu)}
.bar{height:8px;background:var(--tag);border-radius:var(--r-xs);position:relative;margin:8px 0}.bar i{position:absolute;top:0;bottom:0;border-radius:var(--r-xs)}.bar u{position:absolute;left:50%;top:-3px;bottom:-3px;border-left:1px dashed var(--mu)}
.kv{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;font-size:13px}.kv span:nth-child(odd){color:var(--mu)}
.pos{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}.p{border:1px solid var(--bd);border-radius:var(--r-md);padding:12px}
.p h3{margin:0 0 6px;font-size:14px;display:flex;justify-content:space-between;align-items:center}
.t{font-size:11px;padding:0 7px;border-radius:var(--r-sm);background:var(--tag);margin-right:4px;white-space:nowrap}
.news .it{padding:9px 0;border-top:1px solid var(--bd)}.news .it:first-child{border-top:0}.news a{color:var(--ac);text-decoration:none;font-weight:600}.news a:hover{text-decoration:underline}
table{width:100%;border-collapse:collapse;font-size:12.5px}th,td{padding:5px 6px;text-align:right;border-top:1px solid var(--bd);white-space:nowrap}th:first-child,td:first-child{text-align:left}th{color:var(--mu);font-weight:600}
.scroll{overflow-x:auto}
.warn{background:var(--warn-bg);color:var(--warn-fg);border:1px solid var(--warn-bd);padding:7px 11px;border-radius:var(--r-md);margin:8px 0;font-size:13px}
select,.btn{border:1px solid var(--bd);background:var(--card);color:var(--fg);border-radius:var(--r-sm);padding:5px 9px;font:inherit}.btn{cursor:pointer;text-decoration:none;display:inline-block}.iconbtn{display:inline-flex;align-items:center;gap:6px}.iconbtn svg{flex:none}.iconbtn.spinning svg{animation:fcspin .8s linear infinite}.iconbtn:disabled{opacity:.65}@keyframes fcspin{to{transform:rotate(360deg)}}
.ait{padding:8px 0;border-top:1px solid var(--bd);font-size:13px;line-height:1.5}.abtn{min-height:44px;padding:8px 16px;margin:6px 6px 0 0}.bigbtn{min-height:44px;padding:10px 18px}
button:focus-visible,a:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--ac);outline-offset:2px}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
.sg{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}.sc{border:1px solid var(--bd);border-radius:var(--r-md);padding:10px;cursor:pointer;background:var(--card)}.sc.on{border-color:var(--ac);box-shadow:0 0 0 1px var(--ac)}
.sc b{font-size:15px}.sc svg{width:100%;height:34px;display:block;margin-top:4px}
.bnav{display:flex;position:fixed;left:16px;right:16px;bottom:calc(12px + env(safe-area-inset-bottom));z-index:30;background:var(--tab-bg);backdrop-filter:blur(10px);border-radius:var(--r-pill);box-shadow:0 4px 24px rgba(19,23,34,.16);padding:6px}
.inp{border:1px solid var(--bd);background:var(--card);color:var(--fg);border-radius:var(--r-sm);padding:6px 9px;font:inherit;min-width:0}
#tSym,#tSide{border:1px solid var(--bd);background:var(--card);color:var(--fg);border-radius:var(--r-sm);padding:6px 9px;font:inherit}
#tQty{flex:1 1 90px;min-width:80px}
#eqcv{width:100%;display:block}
@media(max-width:820px){
 .pos .kv{grid-template-columns:auto 1fr}.p{padding:10px}
 .card{padding:var(--sp3)}}
table td,table th{padding:6px 7px}
.sres{margin:8px 0}.sres .r{display:flex;gap:8px;align-items:baseline;padding:5px 0;border-top:1px solid var(--bd);font-size:13px}
.sres .r:first-child{border-top:0}.sres .r b{min-width:56px}.sres .r .sp{flex:1}
.fc-switch{position:relative;width:51px;height:31px;flex:none;display:inline-block}.fc-switch input{opacity:0;width:100%;height:100%;margin:0;cursor:pointer}.fc-switch i{position:absolute;inset:0;background:var(--bd);border-radius:var(--r-pill);transition:.2s;pointer-events:none}.fc-switch i::after{content:"";position:absolute;left:2px;top:2px;width:27px;height:27px;background:var(--card);border-radius:50%;box-shadow:0 1px 4px rgba(0,0,0,.25);transition:.2s}.fc-switch input:checked + i{background:var(--brand)}.fc-switch input:checked + i::after{transform:translateX(20px)}.fc-switch input:disabled{cursor:wait}
.fc-row{display:flex;align-items:center;gap:12px;padding:13px 0;border-bottom:1px solid var(--line)}.fc-row:last-child{border-bottom:0}.fc-row .grow{flex:1;min-width:0}
.fc-loadbar{position:fixed;top:0;left:0;height:3px;width:40%;background:var(--accent);z-index:60;animation:fcload 1s ease-in-out infinite alternate}@keyframes fcload{from{left:0;width:35%}to{left:60%;width:35%}}
.iconbtn{width:44px;height:44px;border:0;border-radius:50%;background:transparent;color:var(--ink);display:grid;place-items:center;cursor:pointer;flex:none;padding:0}
.fc-toast{position:fixed;top:calc(10px + env(safe-area-inset-top));left:50%;transform:translateX(-50%);background:var(--ink);color:var(--paper);padding:10px 18px;border-radius:var(--r-pill);z-index:70;font-size:14px;box-shadow:var(--shadow);max-width:88vw;text-align:center}
.dangerbtn{background:var(--down);color:var(--on-brand);border-color:var(--down)}
.skel{height:16px;border-radius:8px;background:var(--tag);margin:12px 0;animation:skelpulse 1.2s ease-in-out infinite alternate}
@keyframes skelpulse{from{opacity:.45}to{opacity:1}}
.view{display:none}.view.on{display:block}
@media(max-width:820px){.two,.three{grid-template-columns:1fr}.price{font-size:32px}canvas{height:300px}.nav{display:none}.wrap{padding:10px}.hdr{padding:8px 10px;gap:8px}body{font-size:15px}
 .bnav{display:flex;position:fixed;left:16px;right:16px;bottom:calc(12px + env(safe-area-inset-bottom));z-index:30;background:var(--tab-bg);backdrop-filter:blur(10px);border-radius:var(--r-pill);box-shadow:0 4px 24px rgba(19,23,34,.16);padding:6px}
 .bnav a{flex:1;text-align:center;border-radius:var(--r-pill);padding:8px 0 6px;color:var(--mu);text-decoration:none;font-size:11px;font-weight:600}.bnav a.on{background:var(--brand);color:var(--on-brand);font-weight:600}.bnav a{min-height:48px}.seg button,.btn,select,.inp{min-height:44px}.bnav a svg{display:block;margin:0 auto 2px}}
</style>
<script nonce="__NONCE__">
__FCUI_JS__
</script>
<script nonce="__NONCE__">
(async function() {
  const panel = document.createElement('div');
  panel.id = 'health-panel';
  panel.style = 'position:fixed;right:8px;bottom:8px;max-width:300px;max-height:60vh;overflow:auto;background:var(--card);border:1px solid var(--bd);border-radius:var(--r-sm);padding:8px;font-size:12px;z-index:100;box-shadow:var(--sh);display:none';
  panel.innerHTML = '<b>源健康</b> <button id="hp-close" style="float:right;font-size:10px;padding:0 4px" aria-label="关闭健康面板">×</button><pre id="health-json" style="margin:4px 0;white-space:pre-wrap;font-size:11px"></pre>';
  (document.body || document.documentElement).appendChild(panel);  // 脚本在 head 执行时 body 尚不存在
  const _hpc = document.getElementById('hp-close'); if (_hpc) _hpc.onclick = () => { panel.style.display = 'none'; };
  // 显示/隐藏切换按钮加在 header
  const toggle = document.createElement('button');
  toggle.textContent = '健康';
  toggle.style = 'margin-left:8px;padding:2px 8px;font-size:11px';
  toggle.onclick = () => { panel.style.display = panel.style.display === 'none' ? 'block' : 'none'; if(panel.style.display==='block')refresh(); };
  document.addEventListener('DOMContentLoaded', () => { const nav = document.querySelector('.nav'); if (nav) nav.appendChild(toggle); });
  async function refresh() {
    if(panel.style.display==='none')return;  // 面板关闭时不拉 /api/health（验收补：省无谓请求）
    try {
      const r = await fetch('/api/health');
      const d = await r.json();
      const h = d.health || {};
      const lines = Object.entries(h).map(([k,v]) => `${k}: ${v.status||'?'}${v.err?' ['+v.err+']':''}`);
      document.getElementById('health-json').textContent = lines.join('\n');
    } catch (e) {
      document.getElementById('health-json').textContent = 'fetch failed: ' + e;
    }
  }
  setInterval(refresh, 15000);
  refresh();
})();
</script>
</head><body>
<div id="health-panel-anchor"></div>
<div class="hdr"><button class="iconbtn" id="globalMenu" aria-label="总菜单"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16"/></svg></button><span class="brand"><img class="logo" src="/logo.png" alt="Forest Clock 森林时钟 Logo" width="32" height="32">森林时钟</span>
 <span class="sp"></span>
 <button class="iconbtn" id="pageMenu" aria-label="本页菜单"><svg viewBox="0 0 24 24" width="22" height="22" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></svg></button></div>
<div class="wrap">
<div class="warn" id="warn" style="display:none"></div>

<div class="view" id="v-market">
 <div class="card" style="padding-bottom:8px">
  <div class="row" style="margin-top:0"><div class="seg" id="mtop"></div><span class="sp"></span><span class="sub" id="asof"></span></div>
 </div>
 <div id="mkt-coin" style="display:none">
  <div class="card">
   <div class="sub" id="pair"></div>
   <div><span class="price" id="px">—</span> <span class="sub">USDT</span> <b id="chg"></b></div>
  </div>
  <div class="two" id="pcards"><div class="card pc"><h2>预测加载中</h2><div class="skel"></div><div class="skel" style="width:60%"></div></div></div>
  <section class="card"><h2 id="statsTitle">比特币涨跌幅</h2><div class="stats" id="stats"></div></section>
  <div class="card">
   <div class="row"><div class="seg" id="rng"></div><span class="sp"></span><div class="seg" id="sty"></div></div>
   <div class="row" style="margin-top:0"><span class="sub">预测线：</span><div class="seg" id="fcs"></div><span class="sp"></span><div class="seg" id="mks"></div></div>
   <canvas id="cv"></canvas>
   <div class="sub" id="note"></div>
  </div>
 </div>
 <div id="mkt-stock" style="display:none">
  <div class="card"><h2>股票 <span class="sub">雅虎财经公开行情，仅看 K 线（美股交易时段外图是静止的）</span></h2>
   <div class="row" style="margin-top:0"><input id="sq" class="inp" placeholder="搜索代码或名称，如 NVDA / 特斯拉" autocomplete="off">
    <button class="btn" id="sgo">搜索</button><span class="sp"></span><span class="sub" id="smk"></span></div>
   <div id="sres" class="sres"></div>
   <div class="sg" id="sg"></div></div>
  <div class="card">
   <div><b id="snm" style="font-size:22px">—</b> <span class="price" id="spx" style="font-size:30px">—</span> <b id="schg"></b>
    <button class="btn" id="sdel" style="margin-left:8px">移除关注</button></div>
   <div class="row"><div class="seg" id="srng"></div><span class="sp"></span><div class="seg" id="ssty"></div></div>
   <canvas id="cv2"></canvas>
   <div id="fundbox" class="sub">基本面加载中…</div>
  </div>
 </div>
 <div class="card" id="whaleCard"><h2>巨鲸在做什么<span class="sub" id="monsum"></span></h2>
  <div class="seg" id="montab" style="margin-bottom:8px"></div>

  <!-- 巨鲸一级菜单（原型第二版：横排胶囊 + 持仓卡片；管理收进 ··· 巨鲸管理） -->
  <div id="mon-whale">
   <div class="chips" id="whaleChips" role="tablist" aria-label="选择巨鲸"></div>
   <section class="card" style="margin:4px 0 0">
    <h2 id="whaleTitle"></h2>
    <div id="whaleHistTotal" class="muted" style="margin-top:8px">加入后总盈亏 —</div>
    <div id="whaleHistFloat" class="muted">其中浮盈浮亏 —（还没落袋）</div>
    <button class="expand" id="whaleHistBtn">查看历史 ›</button>
    <div id="whaleHistDetail" style="display:none"></div>
    <div id="wposCards"></div>
    <button class="expand" id="whaleExpand" style="display:none"></button>
   </section>
   <div class="sub" id="whsum" style="margin-top:6px"></div>
   <div class="sub" id="wtl"></div>
  </div>

  <div id="mon-chain" style="display:none">
   <div class="sub" id="chsum" style="margin-bottom:4px;"></div>
   <div class="scroll"><table id="chpnl"></table></div>
   <div class="sub" style="margin:8px 0 4px;">最近变动</div>
   <div class="scroll" style="max-height:260px;"><table id="chtx"></table></div>
   <div class="sub" id="chrl"></div>
  </div>
 </div>
</div>

<div class="view" id="v-position">
 <div class="card"><h2>我的模拟账户<span class="sub">现货 + 合约（独立账户 / 逐仓），统一总资产</span></h2>
  <p id="acctSummary" style="margin:2px 0 10px"></p><div class="kv" id="wallet"></div>
  <div class="seg" id="accttab" style="margin:10px 0"></div>
  <div id="acct-body"></div>
  <div class="sub" style="margin:6px 0 2px">总资产曲线（后台每分钟记录）</div>
  <canvas id="eqcv" style="height:180px"></canvas>
  <div class="sub" id="myerr" style="color:var(--dn)"></div></div>
 <div class="card"><h2>总览</h2><div class="kv" id="psum"></div></div>
 <div class="card"><h2>软件模拟仓（4 笔：BTC/ETH × 短线/长线，各本金 10,000 USDT，仅模拟）</h2>
  <div class="seg" id="ptab" style="margin-bottom:10px"></div>
  <div class="pos" id="pos"></div></div>
 <div class="card"><h2>账户风险（只读）</h2><div id="riskbody" class="sub">加载中…</div></div>
 <div class="card"><button class="btn" id="histtoggle">📜 显示预测历史与回测</button>
  <span class="sub">（点开才加载，默认隐藏）</span></div>
 <div id="histwrap" style="display:none">
  <div class="card"><h2>历史判断存档</h2>
   <div class="sub" style="margin-bottom:8px">每次预测、到期后的实际结果、对错都会永久存进本机数据库（history.db），可导出 CSV 做后续分析。</div>
   <div class="row"><select id="hk"></select><select id="hs"><option value="all">全部状态</option><option value="resolved">已核对</option><option value="open">待核对</option></select>
    <select id="hh"><option value="all">对错不限</option><option value="1">只看判断对的</option><option value="0">只看判断错的</option></select>
    <span class="sp"></span><a class="btn" href="/api/export?table=predictions">导出预测 CSV</a><a class="btn" href="/api/export?table=trades">导出交易 CSV</a><a class="btn" href="/api/export?table=equity">导出权益 CSV</a></div>
   <div class="scroll"><table id="hsum"></table></div><div class="sub" id="hwf" style="margin-top:6px"></div>
  </div>
  <div class="two"><div class="card"><h2>滚动命中率（最近 100 条）<span class="sub" id="hrk"></span></h2><canvas id="cvr" style="height:200px"></canvas></div>
   <div class="card"><h2>四个仓位权益曲线</h2><canvas id="cve" style="height:200px"></canvas><div class="sub" id="hleg"></div></div></div>
  <div class="card"><h2>校准：预测概率 vs 实际上涨比例 <span class="sub" id="hck"></span></h2><div class="scroll"><table id="hcal"></table></div></div>
  <div class="card"><h2>判断记录</h2><div class="scroll"><table id="hp"></table></div><div class="row"><button class="btn" id="more">加载更多</button></div></div>
 </div>
 <div class="card"><h2>最近成交<span class="sub" id="trsum"></span></h2><div class="scroll"><table id="trades"></table></div>
  <div class="row" style="margin-bottom:0"><button class="btn" id="trmore">显示全部</button></div></div>
</div>

<div class="view" id="v-message">
 <div class="seg" id="msgSeg"><button data-m="alert">提醒</button><button data-m="news">新闻</button></div>
 <div id="msg-alert">
  <div class="card"><div id="ahealth" class="sub">加载中…</div></div>
  <div class="card"><div class="fc-row" style="border:0"><div class="grow"><b>链上追踪</b><div class="muted" style="color:var(--mu)">大额转账与地址列表</div></div><button class="wchip" id="chainEntry">查看 ›</button></div></div>
  <div class="card"><h2>提醒</h2><div id="aalerts" class="sub">加载中…</div>
  <div class="row" style="margin-bottom:0"><span class="sub" id="asum"></span></div></div>
  <div class="card"><h2>账户风险（只读）</h2><div id="arisk" class="sub">加载中…</div></div>
 </div>
 <div id="msg-news" style="display:none">
  <div class="card news"><h2>新闻 <span class="seg" id="nf"></span></h2><div id="hl"></div><div id="news"></div><div class="sub" id="src"></div></div>
 </div>
</div>
</div>
<div class="bnav" id="bnav" role="navigation" aria-label="移动端主导航"></div>

<script nonce="__NONCE__">
const $=s=>document.querySelector(s);
const h=(t,a={},...c)=>{const e=document.createElement(t);for(const[k,v]of Object.entries(a)){if(k==='class')e.className=v;else if(k==='style')e.style.cssText=v;else if(k.startsWith('on')&&typeof v==='function')e.addEventListener(k.slice(2),v);else e.setAttribute(k,v)}for(const x of c.flat()){if(x==null)continue;e.append(x.nodeType?x:document.createTextNode(String(x)))}return e};
const fmt=(x,d=2)=>x==null||!isFinite(x)?'—':Number(x).toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
const sg=(x,d=2)=>{if(x==null||!isFinite(x))return '—';const v=Math.round(x*10**d)/10**d||0;return (v>=0?'+':'')+fmt(v,d)};
const pc=(x,d=2)=>x==null||!isFinite(x)?'—':(Math.abs(x)>=1000?sg(x/1000,2)+'K':sg(x,d))+'%';
const cls=x=>x>=0?'up':'dn';
const tm=(t,withDate)=>{const d=new Date(t),p=n=>String(n).padStart(2,'0');return (withDate?p(d.getMonth()+1)+'-'+p(d.getDate())+' ':'')+p(d.getHours())+':'+p(d.getMinutes())};
const _etagCache={};
const api=async u=>{const h=_etagCache[u]&&_etagCache[u].etag?{'If-None-Match':_etagCache[u].etag}:{};const r=await fetch(u,{headers:h});if(r.status===304&&_etagCache[u])return _etagCache[u].json;const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);const et=r.headers.get('ETag');if(et)_etagCache[u]={etag:et,json:j};return j};
const S={state:null,sym:'BTCUSDT',hist:{k:'all',off:0},sig:{},mtop:'BTCUSDT',mon:'whale',posTab:'all',hist:false,acctAcct:'spot',acctSig:null,whaleExpanded:{},whaleRedraw:{},whaleSel:null,whaleEdit:null,msgTab:'alert',whaleHistOpen:false};
const sig=(k,o)=>{const s=JSON.stringify(o);if(S.sig[k]===s)return false;S.sig[k]=s;return true};
const NAME={BTCUSDT:'Bitcoin',ETHUSDT:'Ethereum'},SHORT={BTCUSDT:'BTC',ETHUSDT:'ETH'};
const HZN={short:'未来1小时',long:'未来15天'},KEYN={BTC_short:'BTC 短线',ETH_short:'ETH 短线',BTC_long:'BTC 长线',ETH_long:'ETH 长线'};
const DIR={1:'看多 ▲',[-1]:'看空 ▼',0:'观望'};const dcol=d=>d>0?'up':d<0?'dn':'mu';
function seg(box,items,cur,fn){box.replaceChildren(...items.map(([k,l])=>{const b=h('button',{class:k===cur?'on':''},l);b.onclick=()=>fn(k);return b}))}

/* ---------- 图表（面积/蜡烛；加密货币按时间轴并画预测扇形；股票按序号轴） ---------- */
class Chart{
 constructor(cv,o){this.cv=cv;this.o=o;Object.assign(this,{bars:[],hover:-1,style:'area',range:o.range,sym:o.sym,prev:null,ims:60000,limit:100,fc:'auto',showMarks:false,marks:[],err:'',d0:0,d1:1,cw:1});
  cv.addEventListener('mousemove',e=>this.setHover(e.clientX));cv.addEventListener('mouseleave',()=>{this.hover=-1;this.draw()});
  cv.addEventListener('touchmove',e=>this.setHover(e.touches[0].clientX),{passive:true})}
 setHover(cx){if(!this.bars.length)return;const r=this.cv.getBoundingClientRect(),f=(cx-r.left)/this.cw;
  if(this.o.mode==='index')this.hover=Math.floor(f*this.bars.length);
  else{const t=this.d0+f*(this.d1-this.d0);let b=-1,bd=1e18;this.bars.forEach((x,i)=>{const d=Math.abs(x[0]+this.ims/2-t);if(d<bd){bd=d;b=i}});this.hover=bd<this.ims*1.5?b:-1}this.draw()}
 async load(){try{const r=await api(this.o.url(this,0));Object.assign(this,{bars:r.bars,ims:r.ims,prev:r.prev_close,limit:r.limit,err:''})}catch(e){this.err='K 线加载失败：'+e.message}this.draw();if(this.showMarks)this.loadMarks()}
 async tail(){if(!this.bars.length)return;try{const r=await api(this.o.url(this,3));for(const b of r.bars){const L=this.bars[this.bars.length-1];if(b[0]===L[0])this.bars[this.bars.length-1]=b;else if(b[0]>L[0])this.bars.push(b);else{const i=this.bars.findIndex(z=>z[0]===b[0]);if(i>=0)this.bars[i]=b}}
  while(this.bars.length>this.limit&&this.o.mode==='time')this.bars.shift();if(r.prev_close)this.prev=r.prev_close;this.draw()}catch(e){}}
 hz(){return this.fc==='auto'?(['1h','24h','1w'].includes(this.range)?'short':'long'):this.fc}
 async loadMarks(){if(this.o.mode!=='time'||!this.showMarks||!this.bars.length)return;try{this.marks=await api(`/api/hist/marks?k=${SHORT[this.sym]}_${this.hz()}&since=${this.bars[0][0]}`)}catch(e){this.marks=[]}this.draw()}
 cone(){const st=S.state;this.note='';if(this.o.mode!=='time'||this.fc==='off'||!st||!this.bars.length)return null;
  const v=st.preds[SHORT[this.sym]+'_'+this.hz()];if(!v||v.p==null)return null;
  if(v.H>(this.bars[this.bars.length-1][6]-this.bars[0][0])*1.2){this.note=(this.hz()==='long'?'15天':'1小时')+'预测在当前区间放不下，请切换区间（15天预测请选 1个月/3个月/1年）';return null}
  const p0=v.price0;return {t:v.t,H:v.H,p0,mu:v.mu,sig:v.sig,dir:v.dir,p:(v.p_cal!=null?v.p_cal:v.p),lo:p0*(1+v.q10),hi:p0*(1+v.q90),lab:HZN[this.hz()],cred:v.cred}}
 draw(){const cv=this.cv,ctx=cv.getContext('2d'),dpr=window.devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;
  cv.width=W*dpr;cv.height=H*dpr;ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,W,H);
  const B=this.bars,st=getComputedStyle(document.documentElement),C=n=>st.getPropertyValue(n).trim(),UP=C('--up'),DN=C('--dn'),MU=C('--mu'),BD=C('--bd'),FG=C('--fg'),CARD=C('--card');
  ctx.font='11px -apple-system,sans-serif';if(!B.length){ctx.fillStyle=MU;ctx.fillText(this.err||'加载中…',16,28);return}
  const cd=this.style==='candle',idx=this.o.mode==='index',pR=62,pB=22,pT=10,vH=cd?40:0,cw=W-pR,ch=H-pB-pT-vH,N=B.length;this.cw=cw;
  const cone=this.cone(),d0=B[0][0];let d1=B[N-1][6]+1;if(cone)d1=Math.max(d1,cone.t+cone.H);this.d0=d0;this.d1=d1;
  const xi=i=>idx?(i+.5)/N*cw:(B[i][0]+this.ims/2-d0)/(d1-d0)*cw,xt=t=>(t-d0)/(d1-d0)*cw;
  let lo=Infinity,hi=-Infinity;for(const b of B){lo=Math.min(lo,cd?b[3]:b[4]);hi=Math.max(hi,cd?b[2]:b[4])}
  if(this.prev){lo=Math.min(lo,this.prev);hi=Math.max(hi,this.prev)}if(cone){lo=Math.min(lo,cone.lo);hi=Math.max(hi,cone.hi)}
  const pad=(hi-lo)*.06||hi*.001;lo-=pad;hi+=pad;const Y=v=>pT+(hi-v)/(hi-lo)*ch;
  ctx.lineWidth=1;ctx.strokeStyle=BD;ctx.fillStyle=MU;const dp=hi<100?3:hi<1000?2:0;
  for(let k=0;k<=5;k++){const v=lo+(hi-lo)*k/5,y=Y(v);ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(cw,y);ctx.stroke();ctx.fillText(fmt(v,dp),cw+6,y+4)}
  const small=this.ims<86400000,wd=!small||this.ims>=3600000||(idx&&this.range!=='1d');for(let k=0;k<6;k++){const i=Math.min(N-1,Math.floor((k+.5)*N/6));ctx.fillText(tm(B[i][0],wd),Math.max(0,xi(i)-(wd?22:16)),H-6)}
  const last=B[N-1][4],base=this.prev??B[0][1],col=last>=base?UP:DN,bw=Math.max(1,(idx?cw/N:this.ims/(d1-d0)*cw)*.7);
  if(cd){const mv=Math.max(...B.map(b=>b[5]))||1;B.forEach((b,i)=>{const c=b[4]>=b[1]?UP:DN,x=xi(i);ctx.strokeStyle=ctx.fillStyle=c;ctx.beginPath();ctx.moveTo(x,Y(b[2]));ctx.lineTo(x,Y(b[3]));ctx.stroke();
   const y1=Y(b[1]),y2=Y(b[4]);ctx.fillRect(x-bw/2,Math.min(y1,y2),bw,Math.max(1,Math.abs(y2-y1)));ctx.globalAlpha=.3;ctx.fillRect(x-bw/2,H-pB-b[5]/mv*vH,bw,b[5]/mv*vH);ctx.globalAlpha=1})}
  else{const g=ctx.createLinearGradient(0,pT,0,pT+ch);g.addColorStop(0,col+'55');g.addColorStop(1,col+'00');ctx.beginPath();B.forEach((b,i)=>i?ctx.lineTo(xi(i),Y(b[4])):ctx.moveTo(xi(i),Y(b[4])));
   ctx.strokeStyle=col;ctx.lineWidth=1.7;ctx.stroke();ctx.lineTo(xi(N-1),pT+ch);ctx.lineTo(xi(0),pT+ch);ctx.closePath();ctx.fillStyle=g;ctx.fill()}
  if(this.prev){const y=Y(this.prev);ctx.setLineDash([2,3]);ctx.strokeStyle=MU;ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(cw,y);ctx.stroke();ctx.setLineDash([]);
   ctx.fillStyle=MU;ctx.fillRect(cw+1,y-9,pR-2,18);ctx.fillStyle='#fff';ctx.fillText(fmt(this.prev,dp),cw+5,y+4)}
  if(this.showMarks&&!idx)for(const m of this.marks){const x=xt(m.t),y=Y(m.price);if(x<0||x>cw)continue;ctx.fillStyle=!m.resolved?MU:m.hit?UP:DN;ctx.beginPath();
   if(m.d>0){ctx.moveTo(x,y-7);ctx.lineTo(x-3.5,y-1);ctx.lineTo(x+3.5,y-1)}else{ctx.moveTo(x,y+7);ctx.lineTo(x-3.5,y+1);ctx.lineTo(x+3.5,y+1)}ctx.closePath();ctx.fill()}
  if(cone){const cc=cone.dir>0?UP:cone.dir<0?DN:MU,x0=xt(cone.t),pts=[];for(let u=0;u<=1.001;u+=.05){pts.push([u,cone.p0*(1+cone.mu*u),cone.p0*(1+cone.mu*u+1.2816*cone.sig*Math.sqrt(u)),cone.p0*(1+cone.mu*u-1.2816*cone.sig*Math.sqrt(u))])}
   const X=u=>xt(cone.t+u*cone.H);ctx.beginPath();pts.forEach(q=>ctx.lineTo(X(q[0]),Y(q[2])));[...pts].reverse().forEach(q=>ctx.lineTo(X(q[0]),Y(q[3])));ctx.closePath();ctx.globalAlpha=.2;ctx.fillStyle=cc;ctx.fill();ctx.globalAlpha=1;
   ctx.strokeStyle=cc;ctx.lineWidth=1.5;ctx.setLineDash([5,3]);ctx.beginPath();pts.forEach((q,i)=>i?ctx.lineTo(X(q[0]),Y(q[1])):ctx.moveTo(X(q[0]),Y(q[1])));ctx.stroke();ctx.setLineDash([]);
   ctx.beginPath();ctx.arc(x0,Y(cone.p0),3.5,0,7);ctx.fillStyle=cc;ctx.fill();
   const L=[`${cone.lab}：${this.hz()==='long'?'参考（校准）':DIR[cone.dir]} ${fmt(Math.max(cone.p,1-cone.p)*100,0)}%`,`预期 ${sg(cone.mu*100,2)}%  区间 ${sg((cone.lo/cone.p0-1)*100,1)}~${sg((cone.hi/cone.p0-1)*100,1)}%`],bw2=Math.max(...L.map(s=>ctx.measureText(s).width))+14;
   let bx=Math.min(cw-bw2-4,Math.max(4,xt(cone.t+cone.H)-bw2)),by=Y(cone.hi)-44;if(by<pT+2)by=Y(cone.lo)+8;ctx.fillStyle=CARD;ctx.globalAlpha=.92;ctx.fillRect(bx,by,bw2,38);ctx.globalAlpha=1;ctx.strokeStyle=cc;ctx.lineWidth=1;ctx.strokeRect(bx,by,bw2,38);
   ctx.fillStyle=cc;ctx.font='bold 12px -apple-system,sans-serif';ctx.fillText(L[0],bx+7,by+16);ctx.font='11px -apple-system,sans-serif';ctx.fillStyle=FG;ctx.fillText(L[1],bx+7,by+31)}
  const yl=Y(last);ctx.fillStyle=col;ctx.fillRect(cw+1,yl-9,pR-2,18);ctx.fillStyle='#fff';ctx.fillText(fmt(last,hi<100?3:2),cw+4,yl+4);
  if(this.hover>=0&&this.hover<N){const b=B[this.hover],x=xi(this.hover);ctx.strokeStyle=MU;ctx.setLineDash([3,3]);ctx.beginPath();ctx.moveTo(x,pT);ctx.lineTo(x,pT+ch);ctx.stroke();ctx.setLineDash([]);
   ctx.fillStyle=FG;ctx.fillText(new Date(b[0]).toLocaleString()+'  开 '+fmt(b[1],dp<2?2:dp)+' 高 '+fmt(b[2],dp<2?2:dp)+' 低 '+fmt(b[3],dp<2?2:dp)+' 收 '+fmt(b[4],dp<2?2:dp)+' 量 '+fmt(b[5],1),8,pT+10)}
  $('#note')&&this.o.mode==='time'&&($('#note').textContent=this.note||'')}}
const RNG=[['1h','1小时'],['24h','24小时'],['1w','1周'],['1m','1个月'],['3m','3个月'],['1y','1年']];
const SRNG=[['1d','1天'],['5d','5天'],['1mo','1月'],['3mo','3月'],['1y','1年'],['5y','5年']];
const mc=new Chart($('#cv'),{mode:'time',sym:'BTCUSDT',range:'24h',url:(c,t)=>`/api/klines?symbol=${c.sym}&range=${c.range}${t?'&tail='+t:''}`});
const sc=new Chart($('#cv2'),{mode:'index',sym:'NVDA',range:'1d',url:(c,t)=>`/api/sklines?symbol=${c.sym}&range=${c.range}${t?'&tail='+t:''}`});

/* ---------- 导航 ---------- */
/* 底部导航图标：统一描边 SVG（24 网格、1.8 stroke、currentColor），替代 emoji（ui-ux-pro-max P4: SVG icons, no emoji；icons 库无导航条目命中时按通用规范手绘回退） */
function svgIcon(paths){const s=document.createElementNS('http://www.w3.org/2000/svg','svg');s.setAttribute('viewBox','0 0 24 24');s.setAttribute('width','20');s.setAttribute('height','20');s.setAttribute('fill','none');s.setAttribute('stroke','currentColor');s.setAttribute('stroke-width','1.8');s.setAttribute('stroke-linecap','round');s.setAttribute('stroke-linejoin','round');s.setAttribute('aria-hidden','true');for(const d of paths){const p=document.createElementNS('http://www.w3.org/2000/svg','path');p.setAttribute('d',d);s.appendChild(p)}return s}
const NAVICONS={market:['M3 17l5-6 4 3 6-8','M3 21h18'],pos:['M4 8h16v11H4z','M4 8l2-4h12l2 4','M9 21v-5h6v5H9z'],alerts:['M18 9a6 6 0 10-12 0c0 6-2 7-2 7h16s-2-1-2-7','M10 20a2.2 2.2 0 004 0'],news:['M5 5h12v14H6a2 2 0 01-2-2V5z','M17 8h2v9','M8 9h5M8 13h5']};
const VIEWS=[['market','行情','market'],['position','仓位','pos'],['message','消息','alerts']];
async function refreshWhaleFast(){try{const w=await api('/api/whale');if(S.state&&w&&w.addrs){S.state.whale=w;renderWhaleList()}}catch(e){}}
function ctlMsgSeg(){document.querySelectorAll('#msgSeg button').forEach(b=>{b.setAttribute('aria-selected',String((b.dataset.m||'alert')===(S.msgTab||'alert')));b.onclick=()=>{S.msgTab=b.dataset.m;ctlMsgSeg();if(S.view==='message'){if(S.msgTab==='alert')renderAlerts(true);else renderNews()}}});
 const a=$('#msg-alert'),n=$('#msg-news');if(a)a.style.display=(S.msgTab||'alert')==='alert'?'block':'none';if(n)n.style.display=(S.msgTab||'alert')==='news'?'block':'none';}
function nav(){let cur=(location.hash||'#market').slice(1);
 if(cur==='whalehist'){S.whaleHistOpen=true;cur=S.view||'market'}
 const map={market:'market',pos:'position',position:'position',alerts:'message',news:'message',message:'message'};
 if(cur==='alerts')S.msgTab='alert';
 if(cur==='news')S.msgTab='news';
 const v=map[cur]||'market';S.view=v;
 ['market','position','message'].forEach(x=>$('#v-'+x).classList.toggle('on',x===v));
 $('#bnav').replaceChildren(...VIEWS.map(x=>h('a',{href:'#'+x[0],class:x[0]===v?'on':'',...(x[0]===v?{'aria-current':'page'}:{})},svgIcon(NAVICONS[x[2]]),x[1])));
 ctlMsgSeg();
 if(v==='market'){setTimeout(()=>{mc.draw();if(S.mtop==='stock')sc.draw()},0)}
 if(v==='position')refreshWhaleFast();
 if(v==='message'){if(S.msgTab==='alert')renderAlerts(true);else renderNews()}
 if((location.hash||'').slice(1)==='settings')setTimeout(()=>{try{FCUI.openSettings(SETTINGS_DEFS)}catch(e){}},60);}
window.addEventListener('hashchange',nav);

/* ---------- 行情页 ---------- */
function ctlTop(){seg($('#mtop'),[...(S.state?.config?.symbols||['BTCUSDT','ETHUSDT']).map(s=>[s,({BTC:'比特币',ETH:'以太坊'})[SHORT[s]]||SHORT[s]||s.replace(/USDT$/,'')]),['stock','股票']],S.mtop,k=>{
 S.mtop=k;
 if(k!=='stock'){S.sym=k;mc.sym=k;mc.load();loadStats()}
 $('#mkt-coin').style.display=(k==='stock')?'none':'block';
 $('#mkt-stock').style.display=(k==='stock')?'block':'none';
 const _wc=$('#whaleCard');if(_wc)_wc.style.display=(k==='stock')?'none':'';
 ctlTop();renderMarket();
 if(k==='stock'){renderStocks(true);setTimeout(()=>sc.draw(),50)}else{setTimeout(()=>mc.draw(),50)}})}
function ctlMon(){seg($('#montab'),[['whale','🐋 巨鲸'],['chain','🔗 链上地址']],S.mon,k=>{S.mon=k;
 $('#mon-whale').style.display=k==='whale'?'block':'none';$('#mon-chain').style.display=k==='chain'?'block':'none';ctlMon()})}
function ctlMarket(){
 seg($('#rng'),RNG,mc.range,k=>{mc.range=k;ctlMarket();mc.load()});seg($('#sty'),[['area','面积'],['candle','K线']],mc.style,k=>{mc.style=k;ctlMarket();mc.draw()});
 seg($('#fcs'),[['auto','自动'],['short','1小时'],['long','15天'],['off','关闭']],mc.fc,k=>{mc.fc=k;ctlMarket();mc.loadMarks();mc.draw()});
 seg($('#mks'),[['on',mc.showMarks?'✓ 显示历史判断':'显示历史判断']],mc.showMarks?'on':'',()=>{mc.showMarks=!mc.showMarks;ctlMarket();mc.loadMarks();mc.draw()})}
async function loadStats(){try{const r=await api('/api/stats?symbol='+S.sym);const _cn={BTCUSDT:'比特币',ETHUSDT:'以太坊'};const _stEl=$('#statsTitle');if(_stEl)_stEl.textContent=(_cn[S.sym]||S.sym.replace('USDT',''))+'涨跌幅';$('#stats').replaceChildren(...r.rows.map(x=>h('div',{},h('span',{class:'mu'},x.label),h('b',{class:x.pct==null?'mu':cls(x.pct)},pc(x.pct)))))}catch(e){}}
function credChip(c){return h('span',{class:'chip '+(c.level==='high'?'ok':c.level==='low'?'bad':'')},'可信度 '+c.text)}
function renderCards(){const st=S.state;if(!st)return;if(!sig('cards'+S.sym,[st.preds,S.sym]))return;const root=$('#pcards');
 root.replaceChildren(...['short','long'].map(hz=>{const k=SHORT[S.sym]+'_'+hz,v=st.preds[k];
  if(!v||v.p==null)return h('div',{class:'card pc'},h('h2',{},HZN[hz]+' 预测'),h('div',{class:'sub'},'预测暂不可用（等待数据或历史不足）'));
  const pu=(v.p_cal!=null?v.p_cal:v.p),isLong=hz==='long',l=Math.min(pu,.5)*100,w=Math.abs(pu-.5)*100,top=v.dir>0||(v.dir===0&&pu>=.5);
  const ann=isLong?`（24h样本${v.calib_n??'—'}·历史命中${v.calib_hit!=null?fmt(v.calib_hit*100,0)+'%':'—'}，未证实优势）`:(v.calib_verdict==='insufficient'?`（样本不足 n=${v.calib_n??0}，仅供参考）`:(v.calib_n!=null?`（样本${v.calib_n}·历史命中${v.calib_hit!=null?fmt(v.calib_hit*100,0)+'%':'—'}）`:'（样本不足，仅供参考）'));
  // 原型第二版：预测只留人话（大字结论+一句把握+区间+提示），技术数据收进「查看详情」
  const hits10=v.calib_hit!=null?Math.round(v.calib_hit*10):null;
  const human=v.calib_verdict==='proven'
    ?`过去十次大约对${hits10}次，仅供参考。`
    :(hits10==null?'历史样本不足，暂时没有可信的把握。':`把握不大，过去十次大约对${hits10}次，跟抛硬币差不多，别当交易依据。`);
  const pf=x=>fmt(x,x<100?3:0);
  return h('div',{class:'card pc'},
   h('h2',{},HZN[hz]+' · '+tm(v.ts)+' 更新'),
   h('div',{class:'big '+dcol(v.dir)},isLong?'参考信息':DIR[v.dir]),
   h('p',{style:'margin:8px 0'},human),
   h('p',{class:'muted',style:'margin:0'},`预计价格在 ${pf(v.price0*(1+v.q10))} 到 ${pf(v.price0*(1+v.q90))} 之间。`),
   h('p',{style:'margin:10px 0 0'},h('span',{class:'badge amber'},'提示'),v.calib_verdict==='proven'?' 仍需结合盘面判断。':' 没有明显机会，先等一等。'),
   h('details',{},
    h('summary',{},'查看详情'),
    h('div',{class:'bar'},h('u'),h('i',{style:`left:${l}%;width:${w}%;background:${pu>=.5?'var(--up)':'var(--dn)'}`})),
    h('div',{class:'kv'},h('span',{},'预期涨跌'),h('b',{class:cls(v.mu)},sg(v.mu*100,3)+'%'),h('span',{},'80%区间'),h('span',{},sg(v.q10*100,2)+'% ~ '+sg(v.q90*100,2)+'%（'+fmt(v.price0*(1+v.q10),v.price0<100?3:0)+' ~ '+fmt(v.price0*(1+v.q90),v.price0<100?3:0)+'）'),
     h('span',{},'预测起点'),h('span',{},fmt(v.price0,v.price0<100?3:2)+' @ '+tm(v.t)),h('span',{},'到期核对'),h('span',{},tm(v.m,true)),
     h('span',{},'波动估计'),h('span',{},'σ '+fmt(v.sig*100,2)+'%（HAR 与 EWMA 各半）'),h('span',{},'概率校准'),h('span',{},'原始 '+fmt(v.p*100,1)+'% → 校准 '+fmt(pu*100,1)+'% '+ann)),
    h('div',{style:'margin:8px 0'},credChip(v.cred),' ',h('span',{class:'chip'},'实时核对 '+(v.live.n?fmt(v.live.hit*100,0)+'%（n='+v.live.n+'，有效≈'+fmt(v.live.neff,0)+'）':'暂无'))),
   h('div',{class:'sub'},'子模型（原始p）：'+v.members.map(m=>`${m.name} ${fmt(m.p*100,0)}%（权重 ${fmt(m.w*100,0)}%）`).join('；')),
   h('div',{class:'sub'},'历史滚动回测（样本外）：'+(v.oos.n?`命中 ${fmt(v.oos.hit*100,1)}%，95%区间 ${fmt(v.oos.lo*100,0)}–${fmt(v.oos.hi*100,0)}%，n=${v.oos.n}（有效独立样本≈${fmt(v.oos.neff,0)}），Brier技能 ${v.oos.bss==null?'—':sg(v.oos.bss,3)}`:'—'))))}))}
function renderNews(){const st=S.state;if(!st)return;const f=S.nf||'all';const hasStk=(st.news.stock_items||[]).length>0;
 const opts=[['all','全部'],['BTC','BTC'],['ETH','ETH'],['股票','关注股']];
 if(!sig('news',[st.news.items,f,hasStk]))return;seg($('#nf'),opts,f,k=>{S.nf=k;renderNews()});
 $('#hl').replaceChildren(h('div',{style:'margin-bottom:6px'},h('b',{},'要点 Highlights'),...st.news.highlights.map(i=>h('div',{},'· '+i.title))));
 let items,empty;
 if(f==='股票'){
  items=(st.news.stock_items||[]).map(i=>({ts:i.ts,title:i.title,link:i.link,tags:['关注股'].concat(i.sym?[i.sym]:[]),sub:(i.publisher||'')}));
  empty='暂无关注股新闻（到「行情 → 股票」添加关注后，这里会出现相关新闻）';
 }else{
  items=st.news.items.filter(i=>f==='all'||i.tags.includes(f)).map(i=>({ts:i.ts,title:i.title,link:i.link,tags:i.tags,sev:i.sev,impact:i.impact,src:i.src,n:i.n}));
  empty='暂无新闻';
 }
 if(!items.length){$('#news').replaceChildren(h('div',{class:'sub'},empty))}
 else $('#news').replaceChildren(...items.map(i=>h('div',{class:'it'},h('div',{},
  h('span',{class:'t'},tm(i.ts*1000,true)),
  i.impact!=null?h('span',{class:'t '+cls(i.impact)},i.impact>=30?'对币价偏利好':i.impact<=-30?'对币价偏利空':'对币价没什么影响'):null,
  ...(i.tags||[]).map(t=>h('span',{class:'t'},t))),
  h('a',{href:i.link,target:'_blank',rel:'noopener noreferrer'},/[\u4e00-\u9fff]/.test(i.title)?i.title:'英文新闻：'+i.title),
  h('div',{class:'sub'},i.src?(i.src.join(' · ')+(i.n>1?'（'+i.n+' 源）':'')):(i.sub||'')))));
 $('#src').textContent='来源：'+Object.entries(st.news.sources).map(([k,v])=>k+(v.ok?'✓':'✗')).join(' ')+'　加密资讯影响分为关键词启发式估计，非投资建议'}
function renderMarket(){const st=S.state;if(!st)return;$('#pair').textContent=NAME[S.sym]+' · '+S.sym+' · Binance 公开行情（仅模拟）';
 const p=st.prices[S.sym];if(p){$('#px').textContent=fmt(p.price,p.price<100?3:2);const c=$('#chg');c.className=cls(p.chg);c.textContent=sg(p.chg)+'  '+sg(p.chg_pct)+'%  24h'}
 $('#asof').textContent='今天 '+tm(Date.now())+' 更新';renderCards();if(S.mtop!=='stock')mc.draw();if(S.mtop==='stock')renderStocks()}

/* ---------- 仓位页 ---------- */
function countdown(ms){if(!ms)return '—';const s=Math.max(0,(ms-Date.now())/1000),d=Math.floor(s/86400),hh=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);return d?d+'天'+hh+'时':hh?hh+'时'+m+'分':m+'分'}
const WHALE_COLLAPSE = 5;   // 巨鲸持仓表默认显示条数，超出折叠
function renderWhaleBox(w, box, sum, tl, title, expandKey){
 if(!w.ok){sum.textContent=title+'：数据获取中…';box.replaceChildren();tl.textContent='';return}
 if(!(w.positions||[]).length){sum.textContent='🐋 '+title+' · 账户价值 $'+fmt(w.account_value,0)+' · 更新 '+tm((w.ts||0)*1000);box.replaceChildren(h('tr',{},h('td',{class:'sub',colspan:'7'},'该地址当前无持仓')));tl.textContent='';return}
 sum.textContent='🐋 '+title+' · 账户价值 $'+fmt(w.account_value,0)+' · 保证金 $'+fmt(w.margin_used,0)+' · 更新 '+tm((w.ts||0)*1000);
 const all=(w.positions||[]).slice().sort((a,b)=>(b.notional||0)-(a.notional||0));
 const expanded=!!S.whaleExpanded[expandKey];
 const list=expanded?all:all.slice(0,WHALE_COLLAPSE);
 const rows=[h('tr',{},h('th',{},'币种'),h('th',{},'方向'),h('th',{},'杠杆'),h('th',{},'仓位规模'),h('th',{},'开仓/均价'),h('th',{},'开仓时间'),h('th',{},'浮盈'))];
 list.forEach(p=>{const px=p.open_avg_px||p.entry_px;rows.push(h('tr',{},
   h('td',{},h('b',{},p.coin)),h('td',{class:p.side==='多'?'up':'dn'},p.side),h('td',{},(p.leverage||'-')+'x'),
   h('td',{},fmt(Math.abs(p.szi),4)+' ≈$'+fmt(p.notional,0)),h('td',{},fmt(px)),
   h('td',{class:'sub'},p.open_ms?tm(p.open_ms):'—'),h('td',{class:p.upnl>=0?'up':'dn'},sg(p.upnl)+'$')))});
 box.replaceChildren(...rows);
 if(all.length>WHALE_COLLAPSE){
   const tlEl=$('#'+expandKey+'tl'), card=tlEl.closest('.card');
   const kls='.whale-more-'+expandKey;
   card.querySelectorAll(kls).forEach(b=>b.remove());
   const btn=h('button',{class:'btn whale-more-'+expandKey,style:'margin-top:6px',onclick:()=>{S.whaleExpanded[expandKey]=!S.whaleExpanded[expandKey];S.whaleRedraw[expandKey]()}},
     expanded?'收起（仅显示前 '+WHALE_COLLAPSE+' 条）':'显示全部（'+all.length+' 条）');
   tlEl.before(btn);
 }
 tl.textContent='持仓异动（新开/平仓/方向反转/增减仓）实时推送到电报与邮件。';
}
function renderWhaleAddr(addr, expandKey){
 // 原型第二版：选中巨鲸的持仓卡片（默认 5 条 + 展开全部）
 const st=S.state;if(!st)return;
 const wl=(st.whale||{}),addrs=wl.addrs||[],snaps=wl.snaps||{};
 const cfg=addrs.find(a=>a.address===addr);
 if(!cfg)return;
 const snap=snaps[addr]||{ok:false,positions:[],ts:0};
 const title=$('#whaleTitle'),box=$('#wposCards'),ex=$('#whaleExpand'),sum=$('#whsum'),tl=$('#wtl');
 const all=(snap.positions||[]).slice().sort((a,b)=>(b.notional||0)-(a.notional||0));
 title.textContent=(cfg.label||addr)+'的持仓 · 共 '+all.length+' 条';
 renderWhaleHistInto(addr);
 const _hb=$('#whaleHistBtn');if(_hb)_hb.onclick=()=>{S.whaleHistOpen=!S.whaleHistOpen;renderWhaleHistInto(addr)};
 sum.textContent=snap.ts?('更新于 '+tm(snap.ts*1000)):'';
 tl.textContent='持仓异动（新开/平仓/方向反转/增减仓）实时推送到电报与邮件。';
 if(!snap.ok){box.replaceChildren(h('p',{class:'muted'},'数据获取中…'));ex.style.display='none';return}
 const expanded=!!S.whaleExpanded[expandKey];
 const list=expanded?all:all.slice(0,5);
 const coinName=c=>c==='BTC'?'比特币':c==='ETH'?'以太坊':c;
 const pxf=x=>x==null?'—':fmt(x,Math.abs(x)<10?4:2);
 box.replaceChildren(...(list.length?list.map(p=>{
   const px=p.open_avg_px||p.entry_px;
   return h('div',{class:'pos'},
     h('div',{class:'top'},
       h('span',{},coinName(p.coin)+' ',h('span',{class:'badge'},p.side==='多'?'做多':'做空'),' ',h('span',{class:'badge amber'},(p.leverage||'-')+'倍')),
       h('span',{class:p.upnl>=0?'up':'dn'},sg(p.upnl)+'$')),
     h('div',{class:'muted',style:'margin-top:6px'},'开仓 '+pxf(px)+' · 现价 '+pxf(p.mark_px||px)+' · 规模 ≈$'+fmt(p.notional,0)));
 }):[h('p',{class:'muted'},'暂时没有持仓。有持仓后会显示在这里。')]));
 ex.style.display=all.length>5?'block':'none';
 ex.textContent=expanded?'收起':'展开全部 '+all.length+' 条';
 ex.onclick=()=>{S.whaleExpanded[expandKey]=!S.whaleExpanded[expandKey];renderWhaleAddr(addr,expandKey)};
}
function renderWhaleList(){
 // 原型第二版一级菜单：横排胶囊选巨鲸（管理类操作见 ··· 巨鲸管理）
 const st=S.state;if(!st)return;
 const wl=(st.whale||{});
 let addrs=(wl.addrs||[]).slice();
 const rank=label=>{for(const k of ['1号','2号','3号'])if(label.includes(k))return {'1号':0,'2号':1,'3号':2}[k];return 99;};
 addrs.sort((a,b)=>{const oa=rank(a.label||''),ob=rank(b.label||'');if(oa!==ob)return oa-ob;return 0});
 if(!S.whaleSel&&addrs.length)S.whaleSel=addrs[0].address;
 const box=$('#whaleChips');
 box.replaceChildren(...addrs.map(a=>{
   const b=h('button',{class:'wchip','aria-selected':String(a.address===S.whaleSel),role:'tab'},a.label||a.address);
   b.onclick=()=>{S.whaleSel=a.address;S.whaleExpanded={};renderWhaleList();renderWhaleAddr(a.address,'w'+a.address.slice(-4))};
   return b;
 }));
}
function watchWhaleAdd(){
 const a=$('#waddr').value.trim(),lab=$('#wlabel').value.trim(),msg=$('#wmsg');
 if(!/^0x[a-fA-F0-9]{40}$/.test(a)){msg.textContent='地址格式不正确';return}
 msg.textContent='';
 postJSON('/api/whale/add',{address:a,label:lab}).then(j=>{
   if(j.error){msg.textContent=j.error;return}
   $('#waddr').value='';$('#wlabel').value='';renderWhaleList();poll();
 }).catch(e=>{msg.textContent='添加失败：'+e.message});
}
function confirmDanger(title,text,btnText,fn){
 const p=FCUI.sheet(title,`<p>${text}</p><div class="fc-row" style="border:0"><button class="btn" id="cf-cancel" style="flex:1;min-height:48px">取消</button><button class="btn dangerbtn" id="cf-ok" style="flex:1;min-height:48px">${btnText}</button></div>`);
 $('#cf-cancel',p).onclick=()=>FCUI.closeSheet();
 $('#cf-ok',p).onclick=()=>{FCUI.closeSheet();fn()};
}
function openResetSheet(principal){
 const p=FCUI.sheet('重置本金',`<p class="muted" style="color:var(--mu)">重置会清空该账户的现金与持仓。</p><div class="fc-row"><div class="grow">本金（美元）</div><input id="rstprin" class="inp" type="number" inputmode="decimal" placeholder="本金（美元）" value="${principal}" style="width:130px"></div><div class="fc-row" style="border:0"><button class="btn" id="rst-cancel" style="flex:1;min-height:48px">取消</button><button class="btn dangerbtn" id="rst-ok" style="flex:1;min-height:48px">确认重置</button></div>`);
 $('#rst-cancel',p).onclick=()=>FCUI.closeSheet();
 $('#rst-ok',p).onclick=()=>{const v=parseFloat($('#rstprin',p).value);if(!isFinite(v)||v<0){FCUI.toast('请输入正确金额');return}FCUI.closeSheet();acctAct({action:'reset',account:S.acctAcct,principal:v})};
}
function watchWhaleRemove(addr){
 const a=(((S.state||{}).whale?.addrs)||[]).find(x=>x.address===addr);
 confirmDanger('移除巨鲸','确定取消关注 '+(a?.label||addr.slice(0,10)+'…')+'？取消后将不再推送它的异动。','确认移除',()=>{
  postJSON('/api/whale/remove',{address:addr}).then(j=>{
   if(j.error){warn(j.error);return}renderWhaleList();poll();
  }).catch(e=>{warn('移除失败：'+e.message)});
 });
}
function watchWhaleCfg(addr,patch){
 if(!patch)return;
 postJSON('/api/whale/config',Object.assign({address:addr},patch)).then(j=>{
   if(j.error){warn(j.error);return}renderWhaleList();poll();
 }).catch(e=>{warn('配置失败：'+e.message)});
}

const _waddEl=$('#wadd'); if(_waddEl)_waddEl.onclick=watchWhaleAdd;
const _waddrEl=$('#waddr'); if(_waddrEl)_waddrEl.addEventListener('keydown',e=>{if(e.key==='Enter')watchWhaleAdd()});
function renderChain(){const st=S.state;if(!st)return;const c=st.chain||{},sum=$('#chsum'),pnl=$('#chpnl'),tx=$('#chtx'),rl=$('#chrl');
 const rows=[h('tr',{},h('th',{},'标注'),h('th',{},'链'),h('th',{},'资产'),h('th',{},'净额'),h('th',{},'成本$'),h('th',{},'现值$'),h('th',{},'估算盈亏$'))];
 (c.pnl||[]).forEach(p=>{rows.push(h('tr',{},
   h('td',{},h('b',{},p.label)),h('td',{},p.chain==='eth'?'ETH':'BTC'),h('td',{},p.asset),
   h('td',{},fmt(p.net,6)),h('td',{},fmt(p.cost_usd,0)),h('td',{},fmt(p.value_usd,0)),
   h('td',{class:(p.pnl_usd||0)>=0?'up':'dn'},p.pnl_usd==null?'—':sg(p.pnl_usd)+'$')))});
 pnl.replaceChildren(...rows);
 const trows=[h('tr',{},h('th',{},'时间'),h('th',{},'标注'),h('th',{},'链'),h('th',{},'资产'),h('th',{},'方向'),h('th',{},'数量'),h('th',{},'≈USD'))];
 (c.recent||[]).slice(0,25).forEach(t=>{trows.push(h('tr',{},
   h('td',{class:'sub'},tm(t.ts*1000)),h('td',{},t.label),h('td',{},t.chain==='eth'?'ETH':'BTC'),h('td',{},t.asset),
   h('td',{class:t.dir==='in'?'up':'dn'},t.dir==='in'?'转入':'转出'),h('td',{},fmt(t.amount,4)),
   h('td',{class:'sub'},t.usd_at==null?'—':'$'+fmt(t.usd_at,0))))});
 tx.replaceChildren(...trows);
 sum.textContent=(c.recent||[]).length?('共 '+(c.pnl||[]).length+' 个地址 · 变动记录 '+(c.recent||[]).length+' 条'):'（首轮仅登记，之后变动实时推送）';
 rl.textContent='每次链上变动（转入/转出）实时推送邮件 + 电报，标注 噪音1 / 噪音2。';
}
function posCard(p){const side=p.side>0?'多':p.side<0?'空':'空仓',on=p.side!==0;
 const kv=on?[['方向',side+' ▲▼'.charAt(p.side>0?1:2)],['名义',fmt(p.notional,0)+' U'],['开仓价',fmt(p.entry)],['现价',fmt(p.price)],['浮盈亏',h('b',{class:cls(p.upnl)},sg(p.upnl)+' U')],['止损',p.stop?fmt(p.stop):'无（≥15天不平）'],['剩余',countdown(p.exit_ms)],['权益',fmt(p.equity)+' U']]
  :[['权益',fmt(p.equity)+' U'],['已实现',sg(p.realized)+' U'],['成交笔数',p.n],['胜率',p.win==null?'—':fmt(p.win*100,0)+'%']];const kids=[];kv.forEach(([a,b])=>kids.push(h('span',{},a),h('span',{},b)));
 return h('div',{class:'p'},h('h3',{},h('span',{},KEYN[p.key]+' · '+(p.hz==='short'?'1小时':'15天')),h('span',{class:'chip '+(p.side>0?'ok':p.side<0?'bad':'')},side)),h('div',{class:'kv'},kids),on?null:h('div',{class:'sub',style:'margin-top:6px'},p.reason||''))}
function ctlPosTab(){seg($('#ptab'),[['all','全部'],['short','短线'],['long','长线']],S.posTab,k=>{S.posTab=k;ctlPosTab();renderPos()})}
async function renderPos(){const st=S.state;if(!st)return;const P=st.positions,eq=P.reduce((a,p)=>a+p.equity,0),up=P.reduce((a,p)=>a+p.upnl,0),re=P.reduce((a,p)=>a+p.realized,0);
 $('#psum').replaceChildren(h('span',{},'总权益'),h('b',{},fmt(eq)+' / '+fmt(st.config.capital*4,0)+' U'),h('span',{},'相对本金'),h('b',{class:cls(eq-st.config.capital*4)},sg(eq-st.config.capital*4)+' U'),h('span',{},'浮动盈亏'),h('b',{class:cls(up)},sg(up)+' U'),h('span',{},'已实现（含成本）'),h('b',{class:cls(re)},sg(re)+' U'),
  h('span',{},'成本模型'),h('span',{},'往返 '+fmt(st.config.cost_rt*100,2)+'%，'+(st.config.strict?'严格模式（预期收益低于成本不开仓）':'主动模式（信号达标即开仓，成本照计）')));
 const shown=S.posTab==='all'?P:P.filter(p=>p.hz===S.posTab);
 $('#pos').replaceChildren(...shown.map(posCard));ctlPosTab();
 renderAcct();renderRisk();
 try{S.trades=await api('/api/hist/trades?limit=30');renderTrades()}catch(e){}}
async function renderRisk(){try{const r=await api('/api/risk');const b=$('#riskbody');if(!b)return;
 const pct=v=>v==null?'—':fmt(v,2)+'%';
 const lines=[h('div',{},h('span',{class:'chip '+(r.stale?'bad':'ok')},(r.stale?'数据可能过期':'数据新鲜')+' · as_of '+r.as_of+(r.stale_sec!=null?'（距上周期 '+fmt(r.stale_sec,0)+'s）':'')),h('span',{class:'sub'},' '+r.note))];
 lines.push(h('div',{},h('b',{},'汇总：'),'模拟名义 '+fmt(r.totals.sim_notional,0)+' U · 浮盈 '+fmt(r.totals.sim_upnl,2)+' U · 手动合约保证金 '+fmt(r.totals.manual_futures_margin,2)+' U · 资金费预估(8h) '+(r.totals.funding_est_8h_total==null?'—':sg(r.totals.funding_est_8h_total,2)+' U')));
 for(const p of r.sim_positions)lines.push(h('div',{},p.key+'：'+(p.side>0?'多':p.side<0?'空':'空仓')+' 名义 '+fmt(p.notional,0)+' U · 浮盈 '+sg(p.upnl,2)+' U · 止损距离 '+(p.stop_distance_pct==null?'—（无止损）':pct(p.stop_distance_pct))+' · 资金费预估 '+(p.funding_est_8h==null?'—':sg(p.funding_est_8h,2)+' U')));
 for(const p of r.manual_positions)lines.push(h('div',{},'手动'+(p.account==='futures'?'合约':'现货')+' '+p.sym+'：'+(p.side>0?'多':'空')+' '+fmt(p.qty,4)+' · 保证金 '+fmt(p.margin,2)+' U · 强平距离 '+(p.liq_distance_pct==null?'—':pct(p.liq_distance_pct))+' · 资金费预估 '+(p.funding_est_8h==null?'—':sg(p.funding_est_8h,2)+' U')));
 const bk=r.broker||{};
 lines.push(h('div',{},'券商模拟盘（只读同步）：'+(!bk.configured?'未配置':bk.ok?('持仓 '+(bk.positions||[]).length+' 笔'+(bk.stale?' · 数据过期':'')):'同步失败'+(bk.error?'：'+bk.error:''))));
 for(const p of (bk.positions||[]))lines.push(h('div',{},'券商 '+p.sym+'：'+(p.side>0?'多':'空')+' '+fmt(p.qty,4)+' @ '+fmt(p.entry,2)));
 lines.push(h('div',{class:'sub'},r.sources.map(s=>s.name+'：'+s.detail).join('；')));
 b.replaceChildren(...lines)}catch(e){const b=$('#riskbody');if(b)b.textContent='风险数据加载失败：'+e.message}}
async function alertAct(act,ev){try{const j=await postJSON('/api/alerts/'+act,{type:ev.type,key:ev.key,direction:ev.direction,minutes:60});
 if(j.error)throw new Error(j.error);S._alertsAt=0;renderAlerts(true)}catch(e){warn('告警操作失败：'+e.message)}}
async function renderAlerts(force){const now=Date.now();if(!force&&S._alertsAt&&now-S._alertsAt<15000)return;S._alertsAt=now;
 const box=$('#aalerts');if(!box)return;
 try{const [hl,al,rk]=await Promise.all([api('/api/health'),api('/api/alerts?limit=30'),api('/api/risk')]);
  const hs=Object.values(hl.health||{}),bad=hs.filter(v=>!v.ok);
  const _deg=(hl.own_health||{}).degraded||[];
  $('#ahealth').replaceChildren(_deg.length?h('div',{},h('span',{class:'badge red'},'数据异常'),' '+_deg.map(d=>d.text).join('；')):h('div',{},h('span',{class:'badge'},'一切正常'),' 数据和通知都在工作。'));
  const evs=al.events||[];$('#asum').textContent=evs.length?('最近 '+evs.length+' 条'):'';
  if(!evs.length)box.replaceChildren(h('div',{class:'sub'},'暂无告警事件记录'));
  else box.replaceChildren(...evs.map(ev=>{
   const btns=[h('button',{class:'btn abtn','aria-label':'确认告警 '+ev.key,onclick:()=>alertAct('ack',ev)},'✓ 确认'),h('button',{class:'btn abtn','aria-label':'静默此告警 60 分钟',onclick:()=>alertAct('snooze',ev)},'🔕 静默60分')];
   if(ev.acked||ev.snoozed)btns.push(h('button',{class:'btn abtn','aria-label':'清除确认与静默，恢复推送',onclick:()=>alertAct('clear',ev)},'恢复推送'));
   return h('div',{class:'ait'},h('div',{},h('span',{class:'t'+(ev.importance==='critical'?' bad':'')},ev.type),h('span',{class:'sub'},tm(ev.ts,true)+' · '+ev.key+(ev.suppressed?' · 已抑制推送':'')+(ev.acked?' · 已确认':'')+(ev.snoozed?' · 静默中':''))),h('div',{},ev.summary||''),h('div',{},...btns))}));
  const rb=$('#arisk');
  rb.replaceChildren(h('div',{},h('span',{class:'chip '+(rk.stale?'bad':'ok')},rk.stale?'数据可能过期':'数据新鲜'),h('span',{class:'sub'},' as_of '+(rk.as_of||'—'))),
   h('div',{},'模拟名义 '+fmt(rk.totals.sim_notional,0)+' U · 浮盈 '+fmt(rk.totals.sim_upnl,2)+' U · 资金费预估(8h) '+(rk.totals.funding_est_8h_total==null?'—':sg(rk.totals.funding_est_8h_total,2)+' U')),
   ...rk.sim_positions.filter(p=>p.side).map(p=>h('div',{},p.key+'：'+(p.side>0?'多':'空')+' 名义 '+fmt(p.notional,0)+' U · 止损距离 '+(p.stop_distance_pct==null?'—（无止损）':fmt(p.stop_distance_pct,2)+'%'))),
   ...rk.manual_positions.filter(p=>p.account==='futures').map(p=>h('div',{},'手动合约 '+p.sym+'：保证金 '+fmt(p.margin,2)+' U · 强平距离 '+(p.liq_distance_pct==null?'—':fmt(p.liq_distance_pct,2)+'%'))),
   h('div',{},'券商模拟盘：'+(!rk.broker||!rk.broker.configured?'未配置':rk.broker.ok?('持仓 '+(rk.broker.positions||[]).length+' 笔'+(rk.broker.stale?' · 过期':'')):'同步失败')));
 }catch(e){box.replaceChildren(h('div',{class:'sub'},'告警数据加载失败：'+e.message))}}
function renderTrades(){const rows=S.trades||[],shown=S.trAll?rows:rows.slice(0,5);
 $('#trades').replaceChildren(h('tr',{},...['时间','仓位','方向','开仓','平仓','净盈亏','原因','持有'].map(x=>h('th',{},x))),...shown.map(t=>h('tr',{},h('td',{},tm(t.ts,true)),h('td',{},KEYN[t.k]),h('td',{},t.side>0?'多':'空'),h('td',{},fmt(t.entry)),h('td',{},fmt(t.exit)),h('td',{class:cls(t.pnl)},sg(t.pnl)+' U'),h('td',{},t.reason),h('td',{},fmt(t.held_h,1)+'h'))));
 $('#trsum').textContent=rows.length?('共 '+rows.length+' 笔'):'';
 $('#trmore').style.display=rows.length<=5?'none':'inline-block';
 $('#trmore').textContent=S.trAll?'收起':'显示全部（'+rows.length+'）'}

/* ---------- 我的模拟账户（现货 + 合约 / 逐仓 / 统一总资产） ---------- */
async function postJSON(url,body,ms=12000){const ac=new AbortController();const t=setTimeout(()=>ac.abort(),ms);
 try{const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:ac.signal,cache:'no-store'});
  const j=await r.json().catch(()=>({error:'响应解析失败 HTTP '+r.status}));if(!r.ok&&j.error==null)j.error='HTTP '+r.status;return j}
 finally{clearTimeout(t)}}

async function acctAct(body){$('#myerr').textContent='';
 try{const j=await postJSON('/api/mypos',body);
  if(j.error){$('#myerr').textContent='操作失败：'+j.error;return false}
  if(j.myacct&&S.state)S.state.myacct=j.myacct;renderAcct();return true}
 catch(e){$('#myerr').textContent=(e.name==='AbortError'?'请求超时，请重试':'操作失败：'+e.message);return false}}

function renderAcct(){const st=S.state;if(!st||!st.myacct)return;const A=st.myacct,W=A.wallet;
 const w=$('#wallet');w.replaceChildren(
  h('span',{class:'sub'},'总资产'),h('b',{class:'big',style:cls(W.equity)},fmt(W.equity,2)+' U'),
  h('span',{class:'sub'},'本金'),h('span',{},fmt(W.principal,2)+' U'),
  h('span',{class:'sub'},'盈亏'),h('b',{class:cls(W.pnl)},sg(W.pnl,2)+' U'+(W.pnl_pct==null?'':'（'+sg(W.pnl_pct,2)+'%）')));
 const _as=$('#acctSummary');if(_as){const _ac=A[S.acctAcct]||{};_as.innerHTML='比本金'+(W.pnl>=0?('多了 <b class="'+cls(W.pnl)+'">'+fmt(W.pnl,0)+'</b>，赚了约 '+fmt(Math.abs(W.pnl_pct||0),1)+'%'):('少了 <b class="'+cls(W.pnl)+'">'+fmt(-W.pnl,0)+'</b>，亏了约 '+fmt(Math.abs(W.pnl_pct||0),1)+'%'))+'。本金 '+fmt(W.principal,0)+' 美元 · 还能用 '+fmt(_ac.cash||0,0)+' 美元';}
 const a=A[S.acctAcct];
 seg($('#accttab'),[['spot','现货'],['futures','合约（逐仓）']],S.acctAcct,k=>{S.acctAcct=k;S.acctSig=null;renderAcct()});
 const body=$('#acct-body');
 // 表单只在账户/本金/持仓结构变化时重建，避免 3s 轮询清空正在输入的内容
 const sig=[S.acctAcct,a&&a.principal,a&&a.positions?a.positions.length:0,a&&a.positions?a.positions.map(p=>p.id+':'+p.qty.toFixed(6)).join(','):''].join('|');
 if(S.acctSig===sig&&body.dataset.built==='1'){acctLive(a);return}
 S.acctSig=sig;body.dataset.built='1';
 if(!a||!(a.principal>0)){
  body.replaceChildren(h('div',{class:'sub',style:'margin-bottom:8px'},'该账户尚未设置本金。填入本金并重置即可开始。'),
   h('div',{class:'row'},h('input',{id:'rstp',class:'inp',type:'number',inputmode:'decimal',step:'any',min:'0',placeholder:'本金（美元）'}),
    h('button',{class:'btn',id:'rstdo'},'设置本金 / 重置账户')),
   h('div',{class:'sub'},'提示：重置会清空该账户的现金与持仓，回到刚设好本金的状态。'));
  $('#rstdo').onclick=()=>{const p=parseFloat($('#rstp').value);if(!(p>=0)){$('#myerr').textContent='请填本金';return}
   confirmDanger('重置账户','将清空现金与持仓，回到刚设好本金的状态。','确认重置',()=>acctAct({action:'reset',account:S.acctAcct,principal:p}))};
  return}
 const isFut=S.acctAcct==='futures';
 // 交易面板
 const mkt=S.mtop==='ETHUSDT'?'ETH':'BTC';
 const px=(st.prices||{})[mkt+'USDT']?st.prices[mkt+'USDT'].price:null;
 const panel=h('div',{class:'p',style:'margin-bottom:10px'},
  h('h3',{},h('span',{},'下单'),h('span',{class:'sub',id:'tPxNow'},'现价 '+(px==null?'—':fmt(px)))),
  h('div',{class:'row',style:'margin-top:6px'},
   h('select',{id:'tSym'},h('option',{value:'BTC'},'BTC'),h('option',{value:'ETH'},'ETH')),
   isFut?h('select',{id:'tSide'},h('option',{value:'1'},'做多'),h('option',{value:'-1'},'做空')):null,
   isFut?h('input',{id:'tLev',class:'inp',type:'number',min:'1',step:'1',value:'10',style:'width:70px',placeholder:'杠杆'}):null,
   h('input',{id:'tQty',class:'inp',type:'number',step:'any',min:'0',placeholder:'数量'}),
   isFut?h('button',{class:'btn',id:'tQuick'},'按保证金'):null),
  h('div',{class:'row',style:'margin-top:0'},
   h('input',{id:'tPx',class:'inp',type:'number',step:'any',min:'0',placeholder:'价格（留空=实时价）',style:'flex:1 1 140px'}),
   h('input',{id:'tFee',class:'inp',type:'number',step:'any',min:'0',value:String(a.fee*100),style:'width:88px',placeholder:'手续费%'}),
   h('button',{class:'btn',id:'tBuy',style:'flex:1 1 100%'},isFut?'开仓':'买入')),
  h('div',{class:'sub'},isFut?'逐仓：开仓冻结保证金 = 名义 ÷ 杠杆，另收手续费；平仓返还保证金 ± 盈亏。':'现货：只做多，买入花现金得币，卖出得现金。'));
 const _tdet=h('details',{id:'tradeDet'},h('summary',{},'下单'));_tdet.append(panel);body.replaceChildren(_tdet);
 const setQty=v=>{$('#tQty').value=v};
 if($('#tQuick'))$('#tQuick').onclick=()=>{const lev=Math.max(1,+$('#tLev').value||1),pr=+$('#tPx').value||px||0;
  if(!pr){$('#myerr').textContent='需要价格（现价未就绪时请手填）';return}setQty(((a.cash*0.95*lev)/pr).toFixed(6))};
 $('#tBuy').onclick=()=>{const sym=$('#tSym').value,qty=parseFloat($('#tQty').value),price=parseFloat($('#tPx').value)||0,
  fee=(parseFloat($('#tFee').value)||0)/100, side=isFut?(+$('#tSide').value):1, lev=isFut?Math.max(1,+$('#tLev').value||1):1;
  if(!(qty>0)){$('#myerr').textContent='请填数量';return}
  acctAct({action:'trade',account:S.acctAcct,op:isFut?'open':'buy',sym,side,qty,price,leverage:lev,fee}).then(ok=>{if(ok){$('#tQty').value=''}})};
 body.append(h('div',{id:'acct-live'}));
 body.append(h('div',{class:'row'},h('span',{class:'sp'}),
  h('button',{class:'btn',onclick:()=>openResetSheet(a.principal)},'重置账户本金/持仓')));
 buildAcctLive(a);
 eqCurve(A.history,s => S.acctAcct==='futures'?s.futures:s.spot, a.principal);
}
function buildAcctLive(a){const box=$('#acct-live');if(!box)return;
 const isFut=S.acctAcct==='futures';
 const cnOf=sym=>({BTCUSDT:'比特币',ETHUSDT:'以太坊'})[sym]||(SHORT[sym]||sym.replace('USDT',''));
 const cards=(a.positions||[]).filter(p=>p.qty).map(p=>h('div',{class:'pos'},
   h('div',{class:'top'},h('span',{},cnOf(p.sym)+' ',h('span',{class:'badge'},p.side>0?'做多':'做空'),' ',h('span',{class:'badge amber'},isFut?('合约 '+p.leverage+'x'):'现货')),
     h('span',{class:cls(p.pnl)},p.pnl==null?'—':sg(p.pnl,0))),
   h('div',{class:'muted',style:'margin-top:6px'},'持有 '+fmt(p.qty,6)+' · 买入价 '+fmt(p.entry)+' · 现价 '+(p.price==null?'—':fmt(p.price))+(isFut?' · 保证金 '+fmt(p.margin,0)+' · 强平价 '+(p.liq==null?'—':fmt(p.liq,0)):'')),
   h('div',{style:'margin-top:8px'},h('button',{class:'btn',onclick:()=>doClose(S.acctAcct,p)},'平仓'))));
 let riskLine;
 if(!isFut)riskLine=h('p',{style:'margin:12px 0 0'},h('span',{class:'badge amber'},'风险'),' 现货没有爆仓风险，跌多少都不会被强平。');
 else{const ds=(a.positions||[]).filter(p=>p.liq&&p.price).map(p=>Math.abs((p.price-p.liq)/p.price*100));riskLine=h('p',{style:'margin:12px 0 0'},h('span',{class:'badge amber'},'风险'),' '+((ds.length)?('最近的强平价离现价约 '+fmt(Math.min(...ds),1)+'%，留意波动。'):'暂无强平数据。'))}
 box.replaceChildren(
  h('div',{class:'kv',style:'margin:4px 0 8px'},
   h('span',{},'权益'),h('b',{class:cls(a.pnl)},fmt(a.equity,2)+' U'),
   h('span',{},'可用现金'),h('span',{},fmt(a.cash,2)+' U'),
   h('span',{},'持仓保证金'),h('span',{},fmt(a.margin,2)+' U'),
   h('span',{},'浮动盈亏'),h('b',{class:cls(a.upnl)},sg(a.upnl,2)+' U')),
  ...(cards.length?cards:[h('div',{class:'sub'},'暂无持仓')]),riskLine);}
function acctLive(a){buildAcctLive(a);
 const st=S.state,el=$('#tPxNow');if(!el)return;const mkt=S.mtop==='ETHUSDT'?'ETH':'BTC',px=(st.prices||{})[mkt+'USDT']?st.prices[mkt+'USDT'].price:null;
 if(px!=null)el.textContent='现价 '+fmt(px);}
function doClose(acct,p){
 const sh=FCUI.sheet('平仓',`<p class="muted" style="color:var(--mu)">${p.sym} 持仓 ${fmt(p.qty,6)}，留空表示全部平仓。</p><div class="fc-row"><div class="grow">平仓数量</div><input id="closeqty" class="inp" type="number" inputmode="decimal" step="any" min="0" placeholder="数量（留空=全部）" style="width:140px"></div><div class="fc-row" style="border:0"><button class="btn" id="close-cancel" style="flex:1;min-height:48px">取消</button><button class="btn dangerbtn" id="close-ok" style="flex:1;min-height:48px">确认平仓</button></div>`);
 $('#close-cancel',sh).onclick=()=>FCUI.closeSheet();
 $('#close-ok',sh).onclick=()=>{const v=$('#closeqty',sh).value.trim();const q=v===''?p.qty:parseFloat(v);if(!(q>0)){FCUI.toast('数量无效');return}FCUI.closeSheet();acctAct({action:'trade',account:acct,op:'close',id:p.id,sym:p.sym,qty:q})};
}

function eqCurve(hist,pick,principal){const cv=$('#eqcv');if(!cv)return;
 const pts=(hist||[]).map(s=>[s.ts,pick(s)]).filter(p=>p[1]!=null);
 const dpr=window.devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;cv.width=W*dpr;cv.height=H*dpr;
 const ctx=cv.getContext('2d');ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,W,H);
 const st=getComputedStyle(document.documentElement),MU=st.getPropertyValue('--mu').trim(),BD=st.getPropertyValue('--bd').trim(),UP=st.getPropertyValue('--up').trim(),DN=st.getPropertyValue('--dn').trim();
 ctx.font='11px -apple-system,sans-serif';
 if(pts.length<2){ctx.fillStyle=MU;ctx.fillText('曲线需要积累数据（后台每分钟记录一次，稍后回来看看）',10,H/2);return}
 const pl=8,pr=8,pt=10,pb=18,cw=W-pl-pr,ch=H-pt-pb;
 let lo=Math.min(...pts.map(p=>p[1]),principal||Infinity),hi=Math.max(...pts.map(p=>p[1]),principal||-Infinity);
 if(hi===lo){hi+=1;lo-=1}const pad=(hi-lo)*0.08;lo-=pad;hi+=pad;
 const x0=pts[0][0],x1=pts[pts.length-1][0]||1;
 const X=t=>pl+(t-x0)/((x1-x0)||1)*cw,Y=v=>pt+(hi-v)/(hi-lo)*ch;
 ctx.strokeStyle=BD;ctx.fillStyle=MU;
 for(let k=0;k<=3;k++){const v=lo+(hi-lo)*k/3,y=Y(v);ctx.beginPath();ctx.moveTo(pl,y);ctx.lineTo(W-pr,y);ctx.stroke();ctx.fillText(fmt(v,0),pl+2,y-2)}
 if(principal){const y=Y(principal);ctx.setLineDash([4,3]);ctx.strokeStyle=MU;ctx.beginPath();ctx.moveTo(pl,y);ctx.lineTo(W-pr,y);ctx.stroke();ctx.setLineDash([])}
 const last=pts[pts.length-1][1],col=last>=(principal||last)?UP:DN;
 ctx.strokeStyle=col;ctx.lineWidth=1.7;ctx.beginPath();pts.forEach((p,i)=>i?ctx.lineTo(X(p[0]),Y(p[1])):ctx.moveTo(X(p[0]),Y(p[1])));ctx.stroke();}

/* ---------- 历史页 ---------- */
function line(cv,series,opt={}){const ctx=cv.getContext('2d'),dpr=window.devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;cv.width=W*dpr;cv.height=H*dpr;ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,W,H);
 const st=getComputedStyle(document.documentElement),MU=st.getPropertyValue('--mu').trim(),BD=st.getPropertyValue('--bd').trim();ctx.font='11px sans-serif';
 const all=series.flatMap(s=>s.pts.map(p=>p[1]));if(!all.length){ctx.fillStyle=MU;ctx.fillText('暂无数据（需要积累）',12,24);return}
 let lo=Math.min(...all,opt.min??Infinity),hi=Math.max(...all,opt.max??-Infinity);if(hi===lo){hi+=1;lo-=1}const pd=(hi-lo)*.08;lo-=pd;hi+=pd;const pl=44,pb=18,pt=8,cw=W-pl-6,ch=H-pb-pt;
 const x0=Math.min(...series.flatMap(s=>s.pts.map(p=>p[0]))),x1=Math.max(...series.flatMap(s=>s.pts.map(p=>p[0])))||1,X=v=>pl+(v-x0)/((x1-x0)||1)*cw,Y=v=>pt+(hi-v)/(hi-lo)*ch;
 ctx.strokeStyle=BD;ctx.fillStyle=MU;for(let k=0;k<=3;k++){const v=lo+(hi-lo)*k/3,y=Y(v);ctx.beginPath();ctx.moveTo(pl,y);ctx.lineTo(W-6,y);ctx.stroke();ctx.fillText(opt.pct?fmt(v*100,0)+'%':fmt(v,0),2,y+4)}
 if(opt.ref!=null){const y=Y(opt.ref);ctx.setLineDash([4,3]);ctx.beginPath();ctx.moveTo(pl,y);ctx.lineTo(W-6,y);ctx.stroke();ctx.setLineDash([])}
 for(const s of series){ctx.strokeStyle=s.color;ctx.lineWidth=1.6;ctx.beginPath();s.pts.forEach((p,i)=>i?ctx.lineTo(X(p[0]),Y(p[1])):ctx.moveTo(X(p[0]),Y(p[1])));ctx.stroke()}
 if(opt.time){ctx.fillStyle=MU;ctx.fillText(tm(x0,true),pl,H-4);const s=tm(x1,true);ctx.fillText(s,W-6-ctx.measureText(s).width,H-4)}}
const KCOL={BTC_short:'__JS_BTC__',ETH_short:'__JS_ETH__',BTC_long:'__JS_DN__',ETH_long:'__JS_UP__'};
const KCOLP=__JS_PALETTE__;
const kcol=(k,i)=>KCOL[k]||KCOLP[((i||0)%KCOLP.length+KCOLP.length)%KCOLP.length];
async function loadHist(reset){if(reset){S.hist.off=0}
 const sel=$('#hk');if(!sel.options.length){sel.replaceChildren(h('option',{value:'all'},'全部仓位'),...Object.entries(KEYN).map(([k,v])=>h('option',{value:k},v)));sel.onchange=()=>loadHist(true);$('#hs').onchange=()=>loadHist(true);$('#hh').onchange=()=>loadHist(true)}
 const k=sel.value;try{const s=await api('/api/hist/summary');
  $('#hsum').replaceChildren(h('tr',{},...['仓位','已核对','命中率','Brier技能','区间覆盖(期望80%)','平均实际涨跌','待核对','成交','累计盈亏'].map(x=>h('th',{},x))),
   ...Object.entries(KEYN).map(([key,name])=>{const r=s.keys[key]||{n:0};return h('tr',{},h('td',{},name),h('td',{},r.n),h('td',{},r.n?fmt(r.hit*100,1)+'%':'—'),h('td',{class:r.bss==null?'':cls(r.bss)},r.bss==null?'样本不足':sg(r.bss,3)),h('td',{},r.n?fmt(r.cover*100,0)+'%':'—'),h('td',{class:r.n?cls(r.avg_ret):''},r.n?sg(r.avg_ret*100,3)+'%':'—'),h('td',{},r.open||0),h('td',{},r.trades?r.trades.c:0),h('td',{class:cls(r.trades?r.trades.pnl:0)},r.trades?sg(r.trades.pnl)+' U':'—'))}));
  $('#hwf').textContent='历史滚动回测（样本外，启动时用历史数据重算）：'+Object.entries(KEYN).map(([key,name])=>{const w=s.wf[key].stats;return name+' '+(w.n?fmt(w.hit*100,1)+'%（n='+w.n+'）':'—')}).join('；')+'。命中率接近 50% 说明目前没有可靠优势。';
  const ck=k==='all'?'BTC_short':k;$('#hck').textContent='（'+KEYN[ck]+'）';const cal=s.calibration.filter(c=>c.k===ck);
  $('#hcal').replaceChildren(h('tr',{},...['预测上涨概率区间','样本数','实际上涨比例','偏差'].map(x=>h('th',{},x))),...cal.map(c=>{const mid=(c.b+.5)/10;return h('tr',{},h('td',{},c.b*10+'%–'+(c.b*10+10)+'%'),h('td',{},c.n),h('td',{},fmt(c.up*100,1)+'%'),h('td',{class:cls(c.up-mid)},sg((c.up-mid)*100,1)+'%'))}));
  const ser=await api('/api/hist/series?k='+ck);$('#hrk').textContent='（'+KEYN[ck]+'，虚线为 50%）';line($('#cvr'),[{color:'__JS_ACC__',pts:ser.rolling.map(r=>[r.i,r.v])}],{pct:1,ref:.5,min:.4,max:.6});
  const eqs=await Promise.all(Object.keys(KEYN).map(async key=>({key,s:(await api('/api/hist/series?k='+key)).equity})));
  line($('#cve'),eqs.map((e,i)=>({color:kcol(e.key,i),pts:e.s.map(r=>[r.ts,r.equity])})),{time:1,ref:S.state?S.state.config.capital:10000});$('#hleg').replaceChildren(...Object.entries(KEYN).map(([key,n],i)=>h('span',{style:'margin-right:10px;color:'+kcol(key,i)},'● '+n)));
  const rows=await api(`/api/hist/preds?k=${k}&status=${$('#hs').value}&hit=${$('#hh').value}&limit=40&offset=${S.hist.off}`);
  const tb=$('#hp');if(reset||!tb.children.length)tb.replaceChildren(h('tr',{},...['预测时间','仓位','方向','概率','预期','区间','起点价','到期价','实际','结果'].map(x=>h('th',{},x))));
  rows.forEach(r=>tb.append(h('tr',{},h('td',{},tm(r.t_pred,true)+(r.src==='warm'?' ·补':'')),h('td',{},KEYN[r.k]),h('td',{class:dcol(r.direction)},DIR[r.direction]),h('td',{},fmt(r.p*100,1)+'%'),h('td',{class:cls(r.mu)},sg(r.mu*100,2)+'%'),h('td',{},sg(r.q10*100,1)+'~'+sg(r.q90*100,1)+'%'),h('td',{},fmt(r.price0)),
   h('td',{},r.resolved?fmt(r.price1):'待核对'),h('td',{class:r.resolved?cls(r.ret):''},r.resolved?sg(r.ret*100,2)+'%':'—'),h('td',{class:r.resolved?(r.hit?'up':'dn'):'mu'},r.resolved?(r.hit?'✓ 对':'✗ 错'):'…'))));
  $('#more').style.display=rows.length<40?'none':'inline-block';$('#more').onclick=()=>{S.hist.off+=40;loadHist(false)}}catch(e){warn('历史加载失败：'+e.message)}}

/* ---------- 股票页 ---------- */
function spark(a,up){const n=a.length,ns='http://www.w3.org/2000/svg',s=document.createElementNS(ns,'svg');s.setAttribute('viewBox','0 0 100 34');s.setAttribute('preserveAspectRatio','none');if(n<2)return s;
 const lo=Math.min(...a),hi=Math.max(...a),Y=v=>30-(v-lo)/((hi-lo)||1)*26,p=document.createElementNS(ns,'polyline');p.setAttribute('points',a.map((v,i)=>(i/(n-1)*100).toFixed(1)+','+Y(v).toFixed(1)).join(' '));
 p.setAttribute('fill','none');p.setAttribute('stroke',up?'var(--up)':'var(--dn)');p.setAttribute('stroke-width','1.6');p.setAttribute('vector-effect','non-scaling-stroke');s.append(p);return s}
function renderStocks(force){const st=S.state;if(!st)return;const q=st.stocks.q;if(!force&&!sig('stocks',[q,sc.sym]))return;$('#sg').replaceChildren(...st.stocks.list.map(s=>{const d=q[s]||{};
  return h('div',{class:'sc'+(sc.sym===s?' on':''),onclick:()=>{sc.sym=s;sc.load();renderStocks(true)}},h('div',{style:'display:flex;justify-content:space-between'},h('b',{},s),h('span',{class:'t'},d.open_now?'交易中':'休市')),
   h('div',{},d.price!=null?fmt(d.price):'—',' ',h('span',{class:d.chg_pct==null?'mu':cls(d.chg_pct)},d.chg_pct==null?'':sg(d.chg_pct)+'%')),d.err&&d.price==null?h('div',{class:'sub'},d.err):spark(d.spark||[],(d.chg_pct||0)>=0))}));
 const d=q[sc.sym]||{};$('#snm').textContent=sc.sym;$('#spx').textContent=d.price!=null?fmt(d.price):'—';const c=$('#schg');c.className=d.chg_pct==null?'mu':cls(d.chg_pct);c.textContent=d.chg_pct==null?'':sg(d.chg_pct)+'% 今日';loadFund()}
function renderFund(f){const b=$('#fundbox');if(!b)return;
 const usd=v=>v==null?'—':(Math.abs(v)>=1e9?'$'+fmt(v/1e9,2)+'B':Math.abs(v)>=1e6?'$'+fmt(v/1e6,1)+'M':'$'+fmt(v,0));
 const when=o=>o?('（截至 '+o.period_end+' · '+o.form+(o.basis==='single_quarter_ytd_diff'?' · 单季(累计相减)':o.basis==='ytd_as_reported'?' · 累计口径':'')+'）'):'';
 if(!f||!f.ok){b.replaceChildren(h('div',{},'基本面暂不可用：'+((f&&f.error)||'未知')),h('div',{class:'sub'},'数据源 SEC EDGAR · as_of '+(f&&f.as_of?tm(f.as_of*1000,true):'—')));return}
 const A=f.annual||{},Q=f.latest_quarter||{};
 b.replaceChildren(h('div',{},h('b',{},f.company||f.symbol),h('span',{class:'sub'},' 基本面快照（SEC EDGAR 年报）· as_of '+tm((f.as_of||0)*1000,true)+(f.stale?' · 可能过期':''))),
  h('div',{class:'kv'},h('span',{},'营收'),h('span',{},usd(A.revenue&&A.revenue.value)+when(A.revenue)),h('span',{},'净利润'),h('span',{},usd(A.net_income&&A.net_income.value)+when(A.net_income)),h('span',{},'经营现金流'),h('span',{},usd(A.operating_cashflow&&A.operating_cashflow.value)+when(A.operating_cashflow)),h('span',{},'营收(最近一季)'),h('span',{},usd(Q.revenue_quarter&&Q.revenue_quarter.value)+when(Q.revenue_quarter)),h('span',{},'摊薄EPS(年报)'),h('span',{},A.eps_diluted?fmt(A.eps_diluted.value,2):'—'),h('span',{},'市值估算'),h('span',{},usd(f.market_cap_est)+'（股本×现价）'),h('span',{},'PE(年报EPS)'),h('span',{},f.pe_est_annual_eps?fmt(f.pe_est_annual_eps,1)+'x':'—')),
  ...(f.gaps||[]).map(g=>h('div',{class:'sub'},g)))}
async function loadFund(){const sym=sc.sym,c=S._fundC||(S._fundC={});const hit=c[sym];if(hit&&Date.now()-hit.t<5*60e3){renderFund(hit.f);return}
 try{const f=await api('/api/stocks/fundamentals?symbol='+encodeURIComponent(sym));c[sym]={t:Date.now(),f};if(sc.sym===sym)renderFund(f)}catch(e){const b=$('#fundbox');if(b)b.textContent='基本面加载失败：'+e.message}}
function ctlStock(){seg($('#srng'),SRNG,sc.range,k=>{sc.range=k;ctlStock();sc.load()});seg($('#ssty'),[['area','面积'],['candle','K线']],sc.style,k=>{sc.style=k;ctlStock();sc.draw()})}
async function stockSearch(){const q=$('#sq').value.trim();if(!q){$('#sres').replaceChildren();return}
 $('#smk').textContent='搜索中…';try{const j=await api('/api/stocks/search?q='+encodeURIComponent(q));
  $('#smk').textContent=j.results.length?'':'无匹配结果';
  $('#sres').replaceChildren(...j.results.map(r=>h('div',{class:'r'},h('b',{},r.symbol),h('span',{class:'sub'},r.name+(r.exch?' · '+r.exch:'')),h('span',{class:'sp'}),
   (S.state&&(S.state.stocks.list||[]).includes(r.symbol))?h('span',{class:'sub'},'已关注'):h('button',{class:'btn',onclick:()=>watchAct('add',r.symbol)},'+ 关注'))))}catch(e){$('#smk').textContent='搜索失败：'+e.message}}
async function watchAct(action,symbol){try{const j=await postJSON('/api/watch',{action,symbol});
 if(j.error){$('#smk').textContent=j.error;return}S.sig={};if(S.state&&j.list)S.state.stocks.list=j.list;renderStocks(true);stockSearch()}catch(e){$('#smk').textContent='操作失败：'+e.message}}
$('#sgo').onclick=stockSearch;$('#sq').addEventListener('keydown',e=>{if(e.key==='Enter')stockSearch()});
$('#sdel').onclick=()=>{if(S.state&&(S.state.stocks.list||[]).length<=1)return;$('#smk').textContent='';watchAct('remove',sc.sym)};

/* ---------- 全局 ---------- */
function warn(t){const w=$('#warn');w.textContent=t;w.style.display=t?'block':'none'}
function renderTop(){const st=S.state;if(!st)return;
 if(st.config&&st.config.symbols&&st.config.symbols.length){for(const s of Object.keys(NAME))delete NAME[s];for(const s of Object.keys(SHORT))delete SHORT[s];for(const s of Object.keys(KEYN))delete KEYN[s];
  for(const s of st.config.symbols){const sh=(st.config.shorts||{})[s]||s.replace(/USDT$/,'');NAME[s]=sh;SHORT[s]=sh;KEYN[sh+'_short']=sh+' 短线';KEYN[sh+'_long']=sh+' 长线'}
  if(!st.config.symbols.includes(S.sym)){S.sym=st.config.symbols[0];mc.sym=S.sym;mc.load()}}
 const errs=Object.entries(st.status.errors||{}).map(([k,v])=>k+': '+v);warn(errs.length?'注意：'+errs.join('；'):'');
 S._phaseTxt=st.status.phase+(st.status.last_cycle?' · 预测 '+tm(st.status.last_cycle*1000):'');
 const t=st.telegram;S._tgTxt=t.enabled?(t.err?'电报异常':'电报已连接'):'电报未配置'}
async function poll(){if(S._polling)return;S._polling=true;try{S.state=await api('/api/state');renderTop();renderWhaleList();if(S.whaleSel)renderWhaleAddr(S.whaleSel,'w'+S.whaleSel.slice(-4));renderChain();syncWhaleDefs((S.state.whale||{}).addrs||[]);const v=(location.hash||'#market').slice(1);
 if(v==='market'){$('#monsum').textContent='巨鲸实时持仓 · 链上变动实时推送';renderMarket()}else if(v==='position'){renderPos()}else if(v==='message'){if((S.msgTab||'alert')==='alert')renderAlerts(false);else renderNews()}}catch(e){warn('状态获取失败：'+e.message)}finally{S._polling=false}}
async function whoami(){try{const w=await api('/api/whoami');S._modeTxt=w.mode==='tailscale'?'Tailscale'+(w.user?' · '+w.user.split('@')[0]:''):'本机'}catch(e){S._modeTxt='连接异常'}}
async function doRefresh(){try{const j=await postJSON('/api/refresh',{});if(j.error){warn('刷新失败：'+j.error);return false}S.sig={};S.acctSig=null;await poll();return true}
 catch(e){warn('刷新失败：'+e.message);return false}}
$('#histtoggle').onclick=()=>{S.hist=!S.hist;$('#histwrap').style.display=S.hist?'block':'none';
 $('#histtoggle').textContent=S.hist?'📜 隐藏预测历史与回测':'📜 显示预测历史与回测';
 if(S.hist)loadHist(true)};
$('#trmore').onclick=()=>{S.trAll=!S.trAll;renderTrades()};
ctlMarket();ctlStock();ctlTop();ctlMon();ctlPosTab();nav();
$('#mkt-coin').style.display=(S.mtop==='stock')?'none':'block';
$('#mkt-stock').style.display=(S.mtop==='stock')?'block':'none';
/* ---------- 通知设置（真实后端开关，阶段 7 第一验收补） ---------- */
let _settingsCache=null;
async function getSettingsCached(){if(!_settingsCache)_settingsCache=api('/api/settings').catch(e=>{_settingsCache=null;throw e});const s=await _settingsCache;setTimeout(()=>{_settingsCache=null},4000);return s}
const TYPE_LABELS={fast_move:'急涨急跌',dip:'回撤提醒',round_level:'整数关口',news:'快讯',whale:'巨鲸异动',chain:'链上变动'};
const SETTINGS_DEFS=Object.keys(TYPE_LABELS).map(t=>({key:'type_'+t,label:TYPE_LABELS[t]+'通知',
  get:async()=>(await getSettingsCached()).alert_types[t],
  set:v=>postJSON('/api/settings/alert-type',{type:t,enabled:v})}));
function syncWhaleDefs(addrs){
  SETTINGS_DEFS.splice(6);
  for(const a of addrs){
    const L=a.label||a.address.slice(0,8);
    SETTINGS_DEFS.push(
      {key:'wtg_'+a.address,whale:L,label:'电报通知',get:async()=>{const w=((await getSettingsCached()).whales||[]).find(x=>x.address===a.address);return w?w.notify_tg:true},set:v=>postJSON('/api/whale/config',{address:a.address,notify_tg:v})},
      {key:'wem_'+a.address,whale:L,label:'邮件通知',get:async()=>{const w=((await getSettingsCached()).whales||[]).find(x=>x.address===a.address);return w?w.notify_email:true},set:v=>postJSON('/api/whale/config',{address:a.address,notify_email:v})},
      {key:'wdg_'+a.address,whale:L,label:'整点汇报',get:async()=>{const w=((await getSettingsCached()).whales||[]).find(x=>x.address===a.address);return w?w.digest:true},set:v=>postJSON('/api/whale/config',{address:a.address,digest:v})});
  }
}
function openWhaleManage(){
 const wl=((S.state||{}).whale?.addrs)||[];
 const rows=wl.map(a=>`<div class="fc-row"><div class="grow"><b>${a.label||a.address}</b><div class="muted" style="color:var(--mu);font-size:13px">提醒门槛 ${fmt(a.move_threshold_usd||0,0)} 美元</div></div><button class="wchip" data-thr="${a.address}">修改门槛</button><button class="wchip" data-rm="${a.address}">移除</button></div>`).join('');
 const p=FCUI.sheet('巨鲸管理',rows+`<button class="expand" id="waddOpen">＋ 关注新地址</button><div id="waddForm" style="display:none"><div class="row" style="border:0"><input id="waddr" class="inp" placeholder="钱包地址（0x…）" autocomplete="off" style="flex:1;min-width:0"><input id="wlabel" class="inp" placeholder="标签（可选）" autocomplete="off" style="flex:1;min-width:0"><button class="btn" id="wadd">关注</button></div><div class="sub" id="wmsg" style="color:var(--dn)"></div></div>`);
 p.querySelectorAll('[data-thr]').forEach(b=>b.onclick=()=>openThreshold(b.dataset.thr));
 p.querySelectorAll('[data-rm]').forEach(b=>b.onclick=()=>watchWhaleRemove(b.dataset.rm));
 const eo=$('#waddOpen',p); if(eo)eo.onclick=()=>{const f=$('#waddForm',p);f.style.display=f.style.display==='none'?'block':'none';const i=$('#waddr',p);if(i)i.focus()};
 const ab=$('#wadd',p); if(ab)ab.onclick=watchWhaleAdd;
 const ai=$('#waddr',p); if(ai)ai.addEventListener('keydown',e=>{if(e.key==='Enter')watchWhaleAdd()});
}
function openThreshold(addr){
 const a=(((S.state||{}).whale?.addrs)||[]).find(x=>x.address===addr); if(!a)return;
 const p=FCUI.sheet('修改门槛',`<p class="muted" style="color:var(--mu)">${a.label||addr}</p><div class="fc-row"><div class="grow">提醒门槛（USD）</div><input id="wthr" class="inp" type="number" inputmode="decimal" placeholder="美元金额" value="${a.move_threshold_usd||10000}" style="width:130px"></div><button class="expand" id="wthrsave">保存</button>`);
 $('#wthrsave',p).onclick=()=>{const v=parseFloat($('#wthr',p).value);if(!isFinite(v)||v<0)return;FCUI.closeSheet();watchWhaleCfg(addr,{move_threshold_usd:v})};
}
function openAccountSheet(){
 const A=(S.state||{}).myacct||{},W=A.wallet||{};
 const p=FCUI.sheet('模拟账户',`<div class="fc-row"><div class="grow">总资产</div><b>${fmt(W.equity,2)} U</b></div><div class="fc-row"><div class="grow">本金</div><b>${fmt(W.principal,2)} U</b></div><button class="fc-menu-item" id="m-reset">重置本金<span>›</span></button>`);
 $('#m-reset',p).onclick=()=>{FCUI.closeSheet();openResetSheet(W.principal||10000)};
}
async function openStatusSheet(){
 let oh={}; try{oh=await api('/api/health')}catch(e){}
 const deg=((oh.own_health||{}).degraded||[]).map(d=>d.text).join('；');
 const fb=(oh.own_health||{}).feedback||{};
 FCUI.sheet('运行状态',`<div class="fc-row"><div class="grow">服务</div><b>运行中</b></div><div class="fc-row"><div class="grow">电报</div><b>${(S._tgTxt||'—').replace('电报','')}</b></div><div class="fc-row"><div class="grow">上次预测</div><b>${S._phaseTxt||'—'}</b></div><div class="fc-row"><div class="grow">自身健康</div><b>${deg||'正常'}</b></div><div class="fc-row"><div class="grow">反馈循环</div><b>${fb.age_sec!=null?Math.round(fb.age_sec/3600)+' 小时前成功':'—'}</b></div>`);
}

/* ---------- 第三版：总菜单（左上）+ 页内菜单（右上 ···）+ 巨鲸历史 ---------- */
const _histCache={};
async function fetchWhaleHist(addr){
 const c=_histCache[addr];if(c&&Date.now()-c.ts<60000)return c.data;
 try{const d=await api('/api/whale/history?addr='+encodeURIComponent(addr));_histCache[addr]={data:d,ts:Date.now()};return d}catch(e){return null}
}
const _usdAbs=x=>x==null?'—':(Math.abs(x)>=10000?fmt(Math.abs(x)/10000,1)+' 万美元':fmt(Math.abs(x),0)+' 美元');
const _usdW=x=>x==null?'—':((x>0?'+ ':x<0?'- ':'')+_usdAbs(x));
const _coinCn=c=>({BTC:'比特币',ETH:'以太坊'})[c]||c;
const _verbCn={open:'开仓',add:'加仓',reduce:'减仓',close:'平仓',reverse:'反转',threshold:'门槛变更'};
function renderWhaleHistInto(addr){
 const tot=$('#whaleHistTotal'),flo=$('#whaleHistFloat'),det=$('#whaleHistDetail'),btn=$('#whaleHistBtn');
 if(!tot)return;
 fetchWhaleHist(addr).then(d=>{
  if(!d||!d.ok){tot.textContent='加入后总盈亏 —';flo.textContent='其中浮盈浮亏 —（还没落袋）';if(det)det.style.display='none';return}
  const sm=d.summary||{},pf=d.profile||{},evs=d.events||[];
  tot.textContent='加入后总盈亏 '+_usdW(sm.total_pnl);
  flo.textContent='其中浮盈浮亏 '+_usdW(sm.floating)+'（还没落袋）';
  if(btn)btn.textContent=S.whaleHistOpen?'收起历史':'查看历史 ›';
  if(!det)return;
  det.style.display=S.whaleHistOpen?'block':'none';
  if(!S.whaleHistOpen)return;
  const rows=[];
  rows.push(h('div',{class:'sub'},'关注于 '+(pf.joined_at?tm(pf.joined_at*1000,true):'—')+(pf.left_at?' · 已取消关注 '+tm(pf.left_at*1000,true)+'（历史保留）':'')+(pf.threshold!=null?' · 提醒门槛 '+fmt(pf.threshold,0)+' 美元':'')));
  rows.push(h('div',{},'已落袋 '+_usdW(sm.realized)+' · 还浮着 '+_usdW(sm.floating)));
  rows.push(h('div',{},'胜率：平仓 '+(sm.closes||0)+' 笔'+(sm.win_rate==null?'，暂无数据':('，赚 '+Math.round(sm.win_rate*(sm.closes||0))+' 笔（'+Math.round(sm.win_rate*100)+'%）'))));
  if(sm.best)rows.push(h('div',{},'最赚一笔：'+tm(sm.best.ts*1000,true)+' '+_coinCn(sm.best.coin)+'，赚 '+_usdAbs(sm.best.pnl)));
  if(sm.worst)rows.push(h('div',{},'最亏一笔：'+tm(sm.worst.ts*1000,true)+' '+_coinCn(sm.worst.coin)+'，亏 '+_usdAbs(sm.worst.pnl)));
  const bc=(d.by_coin||[])[0];
  if(bc&&bc.pnl>0){const totR=(d.by_coin||[]).reduce((a2,x)=>a2+Math.max(0,x.pnl),0);rows.push(h('div',{},'擅长：'+(bc.side==='long'?'做多':'做空')+_coinCn(bc.coin)+(totR>0&&bc.pnl/totR>=0.5?'（赚的钱大半来自这里）':'')))}
  if(evs.length){const e0=evs[0];rows.push(h('div',{},'最近动作：'+tm(e0.ts*1000,true)+' '+(_verbCn[e0.kind]||e0.kind)+' '+_coinCn(e0.coin)+((e0.side==='long'||e0.side==='short')?((e0.side==='long'?'做多':'做空')):'')+(e0.realized_pnl!=null?('，这笔'+(e0.realized_pnl>=0?'赚':'亏')+' '+_usdAbs(e0.realized_pnl)+(e0.estimated?'（预估）':'')):(e0.kind==='threshold'?('：'+(e0.note||'')):''))))}
  (d.monthly||[]).forEach(m=>rows.push(h('div',{class:'sub'},m.month+' 已实现 '+_usdW(m.pnl))));
  rows.push(h('canvas',{id:'whaleCurve',style:'width:100%;height:90px;margin-top:8px'}));
  rows.push(h('div',{class:'sub',style:'margin-top:4px'},'收益曲线（加入后累计盈亏）'));
  evs.slice(0,10).forEach(ev=>rows.push(h('div',{class:'sub'},tm(ev.ts*1000,true)+' · '+(_verbCn[ev.kind]||ev.kind)+' '+_coinCn(ev.coin)+' '+((ev.side==='long'?'做多':ev.side==='short'?'做空':'')+' '+(ev.qty?fmt(ev.qty,4):'')+(ev.price?' @ '+fmt(ev.price,2):'')+(ev.realized_pnl!=null?(' · '+(ev.realized_pnl>=0?'赚':'亏')+' '+_usdAbs(ev.realized_pnl)+(ev.estimated?'（预估）':'')):'')))));
  det.replaceChildren(h('div',{class:'card',style:'margin:8px 0;padding:12px'},...rows));
  requestAnimationFrame(()=>{
   const cv=$('#whaleCurve');if(!cv)return;
   const snaps=(d.snapshots||[]).slice().sort((a,b)=>a.ts-b.ts);
   const pts=snaps.map(sn=>{let rc=0;(d.events||[]).forEach(ev=>{if(ev.realized_pnl!=null&&ev.ts<=sn.ts)rc+=ev.realized_pnl});return(rc+(sn.floating_pnl||0))});
   const dpr=window.devicePixelRatio||1,W=cv.clientWidth||300,H=90;cv.width=W*dpr;cv.height=H*dpr;
   const ctx=cv.getContext('2d');ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,W,H);
   const css=getComputedStyle(document.documentElement);
   if(pts.length<2){ctx.fillStyle=css.getPropertyValue('--mu');ctx.font='12px sans-serif';ctx.fillText('历史快照积累中…',8,20);return}
   const mn=Math.min(...pts,0),mx=Math.max(...pts,0),rg=(mx-mn)||1;
   ctx.strokeStyle=css.getPropertyValue('--bd');ctx.beginPath();const y0=H-(0-mn)/rg*(H-8)-4;ctx.moveTo(0,y0);ctx.lineTo(W,y0);ctx.stroke();
   ctx.strokeStyle=pts[pts.length-1]>=pts[0]?'var(--up)':'var(--down)';ctx.lineWidth=2;ctx.beginPath();
   pts.forEach((v,i)=>{const x=i/(pts.length-1)*(W-4)+2,y=H-(v-mn)/rg*(H-8)-4;i?ctx.lineTo(x,y):ctx.moveTo(x,y)});ctx.stroke();
  });
 });
}
async function openChainSheet(){
 let d={};try{d=await api('/api/chain')}catch(e){}
 const rows=(d.addresses||[]).map(a=>{
  const last=(d.recent||[]).find(r=>(r.label||'')===(a.label||''));
  return h('div',{class:'fc-row'},h('div',{class:'grow'},h('b',{},a.label||a.addr),h('div',{class:'muted',style:'color:var(--mu);font-size:13px'},last?('最近变动：'+tm(last.ts*1000,true)):'暂无变动')));
 });
 const p=FCUI.sheet('链上地址',`<div id="chRows"></div><button class="expand" id="chAddOpen">＋ 关注新地址</button><div id="chAddForm" style="display:none"><div class="row" style="border:0"><input id="chAddr" class="inp" placeholder="地址（0x… 或比特币地址）" autocomplete="off" style="flex:1;min-width:0"><input id="chLabel" class="inp" placeholder="标签（可选）" autocomplete="off" style="flex:1;min-width:0"><button class="btn" id="chAddBtn">关注</button></div><div class="sub" id="chMsg" style="color:var(--dn)"></div></div>`);
 const rc=$('#chRows');if(rc)rc.replaceChildren(...(rows.length?rows:[h('p',{class:'muted'},'暂无链上追踪地址')]));
 const eo=$('#chAddOpen',p);if(eo)eo.onclick=()=>{const f=$('#chAddForm',p);f.style.display=f.style.display==='none'?'block':'none'};
 const ab=$('#chAddBtn',p);if(ab)ab.onclick=()=>{const a=$('#chAddr',p).value.trim(),l=$('#chLabel',p).value.trim();if(a.length<8){$('#chMsg',p).textContent='地址太短';return}postJSON('/api/chain/add',{address:a,label:l}).then(j=>{if(j.error){$('#chMsg',p).textContent=j.error;return}FCUI.closeSheet();openChainSheet()}).catch(e=>{$('#chMsg',p).textContent=e.message})};
}
function openGlobalMenu(){
 const p=FCUI.sheet('森林时钟',`
  <button class="fc-menu-item" id="g-notify">通知设置<span>›</span></button>
  <button class="fc-menu-item" id="g-whale">巨鲸管理<span>›</span></button>
  <button class="fc-menu-item" id="g-chain">链上地址<span>›</span></button>
  <button class="fc-menu-item" id="g-account">模拟账户<span>›</span></button>
  <button class="fc-menu-item" id="g-status">运行状态<span id="g-status-txt">…</span></button>
  <div class="group" style="color:var(--mu);margin-top:14px">调试与反馈</div>
  <button class="fc-menu-item" id="g-test">发送测试通知<span>›</span></button>
  <button class="fc-menu-item" id="g-log">查看日志<span>›</span></button>
  <button class="fc-menu-item" id="g-feedback">反馈问题<span>›</span></button>
  <button class="fc-menu-item" id="g-about">关于<span id="g-ver">版本 —</span></button>`);
 api('/api/settings').then(s2=>{const v=$('#g-ver');if(v&&s2.version)v.textContent='版本 '+s2.version}).catch(()=>{});
 api('/api/health').then(hl=>{const t=$('#g-status-txt');if(t)t.textContent=((hl.own_health||{}).degraded||[]).length?'有异常 ›':'一切正常 ›'}).catch(()=>{const t=$('#g-status-txt');if(t)t.textContent='›'});
 $('#g-notify',p).onclick=()=>{FCUI.closeSheet();FCUI.openSettings(SETTINGS_DEFS)};
 $('#g-whale',p).onclick=()=>{FCUI.closeSheet();openWhaleManage()};
 $('#g-chain',p).onclick=()=>{FCUI.closeSheet();openChainSheet()};
 $('#g-account',p).onclick=()=>{FCUI.closeSheet();openAccountSheet()};
 $('#g-status',p).onclick=()=>{FCUI.closeSheet();openStatusSheet()};
 $('#g-test',p).onclick=()=>{FCUI.closeSheet();postJSON('/api/settings/test-notify',{}).then(j=>FCUI.toast(j.ok?'测试通知已发送':'发送失败：'+(j.error||'未知错误'))).catch(e=>FCUI.toast('发送失败：'+e.message))};
 $('#g-log',p).onclick=async()=>{let lines=[];try{lines=(await api('/api/settings/logs')).lines||[]}catch(e){}FCUI.sheet('日志（最近 60 行）',`<pre style="white-space:pre-wrap;font-size:12px;max-height:55vh;overflow:auto">${lines.map(x=>x.replace(/</g,'&lt;')).join('\n')||'暂无日志'}</pre>`)};
 $('#g-feedback',p).onclick=()=>{const q=FCUI.sheet('反馈问题',`<textarea id="fbText" class="inp" rows="4" placeholder="遇到什么问题？（会保存到本机供开发者查看）" style="width:100%"></textarea><button class="expand" id="fbSend">提交反馈</button>`);
  $('#fbSend',q).onclick=()=>{const t=$('#fbText',q).value.trim();if(!t){FCUI.toast('请先填写内容');return}postJSON('/api/settings/feedback',{text:t}).then(j=>{if(j.error){FCUI.toast('保存失败：'+j.error);return}FCUI.closeSheet();FCUI.toast('反馈已保存')}).catch(e=>FCUI.toast('保存失败：'+e.message))}};
 $('#g-about',p).onclick=()=>{const q=FCUI.sheet('关于',`<p id="aboutVer">森林时钟</p><p class="muted" style="color:var(--mu)">个人行情与巨鲸监控看板（模拟账户，仅供参考，不构成投资建议）。</p>`);api('/api/settings').then(s2=>{const el=$('#aboutVer',q);if(el&&s2.version)el.textContent='森林时钟 · 版本 '+s2.version}).catch(()=>{})};
}
function openSymbolSheet(){
 const syms=((S.state||{}).config||{}).symbols||['BTCUSDT','ETHUSDT'];
 const cn={BTCUSDT:'比特币',ETHUSDT:'以太坊'};
 const stocks=(S.state?.stocks?.list)||[];
 const rows=syms.map(s2=>`<div class="fc-row"><div class="grow"><b>${cn[s2]||s2.replace('USDT','')}</b><div class="muted" style="color:var(--mu);font-size:13px">${s2}</div></div><span class="badge">行情</span></div>`).join('');
 const srows=stocks.map(s2=>`<div class="fc-row"><div class="grow"><b>${s2}</b></div><button class="wchip" data-srm="${s2}">移除</button></div>`).join('');
 const p=FCUI.sheet('标的管理',`<div class="group" style="color:var(--mu);margin-top:10px">加密货币（服务端配置 TB_SYMBOLS）</div>${rows}<div class="group" style="color:var(--mu);margin-top:14px">关注股票</div>${srows||'<p class="muted">暂无关注股票，在行情页股票区添加。</p>'}`);
 p.querySelectorAll('[data-srm]').forEach(b=>b.onclick=()=>{postJSON('/api/watch',{action:'remove',symbol:b.dataset.srm}).then(j=>{if(j.error){FCUI.toast(j.error);return}FCUI.closeSheet();poll()}).catch(e=>FCUI.toast('移除失败：'+e.message))});
}
function openPageMenu(){
 const v=S.view||'market';
 if(v==='market'){
  const fcName={auto:'自动',short:'1小时',long:'15天',off:'关闭'}[mc.fc]||mc.fc;
  const p=FCUI.sheet('行情',`
   <button class="fc-menu-item" id="pm-style">图表样式<span>${mc.style==='area'?'面积':'K线'} ›</span></button>
   <button class="fc-menu-item" id="pm-fc">预测线<span>${fcName} ›</span></button>
   <button class="fc-menu-item" id="pm-marks">显示历史判断<span>${mc.showMarks?'已开':'已关'} ›</span></button>
   <button class="fc-menu-item" id="pm-syms">标的管理<span>›</span></button>`);
  $('#pm-style',p).onclick=()=>{mc.style=mc.style==='area'?'candle':'area';ctlMarket();mc.draw();FCUI.closeSheet();FCUI.toast('图表样式：'+(mc.style==='area'?'面积':'K线'))};
  $('#pm-fc',p).onclick=()=>{const order=['auto','short','long','off'];mc.fc=order[(order.indexOf(mc.fc)+1)%4];ctlMarket();mc.loadMarks();mc.draw();FCUI.closeSheet();openPageMenu()};
  $('#pm-marks',p).onclick=()=>{mc.showMarks=!mc.showMarks;ctlMarket();mc.loadMarks();mc.draw();FCUI.closeSheet();FCUI.toast(mc.showMarks?'已显示历史判断':'已隐藏历史判断')};
  $('#pm-syms',p).onclick=()=>{FCUI.closeSheet();openSymbolSheet()};
 }else if(v==='position'){
  const p=FCUI.sheet('仓位',`
   <button class="fc-menu-item" id="pm-trade">下单<span>›</span></button>
   <button class="fc-menu-item" id="pm-acct">账户切换<span>${S.acctAcct==='futures'?'合约':'现货'} ›</span></button>
   <button class="fc-menu-item" id="pm-reset">重置本金<span>›</span></button>`);
  $('#pm-trade',p).onclick=()=>{FCUI.closeSheet();const d=$('#tradeDet');if(d){d.open=true;d.scrollIntoView({behavior:'smooth',block:'start'})}else FCUI.toast('下单面板未就绪')};
  $('#pm-acct',p).onclick=()=>{FCUI.closeSheet();S.acctAcct=S.acctAcct==='futures'?'spot':'futures';S.acctSig=null;renderAcct();FCUI.toast('已切换到'+(S.acctAcct==='futures'?'合约':'现货')+'账户')};
  $('#pm-reset',p).onclick=()=>{FCUI.closeSheet();const W=(((S.state||{}).myacct||{})[S.acctAcct]||{});openResetSheet(W.principal||10000)};
 }else{
  const p=FCUI.sheet('消息',`
   <button class="fc-menu-item" id="pm-read">全部标为已读<span>›</span></button>
   <button class="fc-menu-item" id="pm-snooze">静默设置<span>›</span></button>
   <button class="fc-menu-item" id="pm-news">新闻来源管理<span>›</span></button>`);
  $('#pm-read',p).onclick=async()=>{FCUI.closeSheet();try{const al=await api('/api/alerts?limit=30');let n=0;for(const ev of (al.events||[])){if(ev.id&&!ev.acked){await postJSON('/api/alerts/ack',{type:ev.type,key:ev.key,direction:ev.direction});n++}}FCUI.toast(n?('已确认 '+n+' 条'):'没有待确认的提醒');renderAlerts(true)}catch(e){FCUI.toast('操作失败：'+e.message)}};
  $('#pm-snooze',p).onclick=()=>{const q=FCUI.sheet('静默设置',`<button class="fc-menu-item" data-sn="15">静默 15 分钟<span>›</span></button><button class="fc-menu-item" data-sn="60">静默 1 小时<span>›</span></button><button class="fc-menu-item" data-sn="360">静默 6 小时<span>›</span></button><button class="fc-menu-item" data-sn="0">取消静默<span>›</span></button><p class="muted" style="color:var(--mu)">静默期间普通提醒不再推送，重要事件仍会推送。</p>`);
   q.querySelectorAll('[data-sn]').forEach(b=>b.onclick=()=>{postJSON('/api/settings/snooze-all',{minutes:+b.dataset.sn}).then(()=>{FCUI.closeSheet();FCUI.toast(+b.dataset.sn>0?('已静默 '+b.dataset.sn+' 分钟'):'已取消静默')}).catch(e=>FCUI.toast('保存失败：'+e.message))})};
  $('#pm-news',p).onclick=()=>{const srcs=((S.state||{}).news||{}).sources||{};FCUI.sheet('新闻来源',Object.entries(srcs).map(([k,v2])=>`<div class="fc-row"><div class="grow">${k}</div><b>${v2.ok?'正常':'异常'}</b></div>`).join('')+`<p class="muted" style="color:var(--mu)">来源开关在服务端配置中维护，本页显示各来源当前状态。</p>`)};
 }
}

FCUI.init({onRefresh:doRefresh,settings:SETTINGS_DEFS,statusShort:()=>S._tgTxt||'',onWhaleManage:openWhaleManage,onChain:()=>openChainSheet(),onAccount:openAccountSheet,onStatus:openStatusSheet,statusHTML:()=>`状态：${S._phaseTxt||'—'}<br>电报：${S._tgTxt||'—'}<br>连接：${S._modeTxt||'本机'}`});
$('#globalMenu').onclick=openGlobalMenu;
$('#pageMenu').onclick=openPageMenu;
const _ce=$('#chainEntry');if(_ce)_ce.onclick=openChainSheet;
mc.load();loadStats();poll();whoami();
setInterval(poll,5000);setInterval(()=>{if(!document.hidden)mc.tail()},5000);setInterval(()=>(S.mtop!=='BTCUSDT'&&S.mtop!=='ETHUSDT')&&sc.tail(),20000);setInterval(()=>mc.load(),300000);setInterval(loadStats,300000);setInterval(()=>mc.loadMarks(),60000);
setInterval(()=>S.hist&&loadHist(true),60000);window.addEventListener('resize',()=>{mc.draw();sc.draw();if(S.state&&S.state.myacct)renderAcct()});
</script></body></html>
"""


PAGE = _build_page()
