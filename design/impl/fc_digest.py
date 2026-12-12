"""森林时钟汇报格式化（智空实现，智深接入数据后调用）。
人话+分板块+变化分析。所有函数纯格式化，不取数据。"""

def _usd(x):
    if x is None: return "未知"
    if abs(x) >= 10000: return f"{x/10000:,.0f} 万美元"
    return f"{x:,.0f} 美元"

def _pct(x):
    return "未知" if x is None else f"{x:+.1f}%"

def _qty(x):
    """数量格式：禁科学计数法；大数千分位整数，小数去尾零。"""
    if x is None:
        return "未知"
    ax = abs(x)
    if ax >= 1000:
        return f"{x:,.0f}"
    if ax >= 1:
        return f"{x:,.3f}".rstrip("0").rstrip(".") or "0"
    return f"{x:,.4f}".rstrip("0").rstrip(".") or "0"

_COIN_CN = {"BTC": "比特币", "ETH": "以太坊"}

def _coin_name(coin):
    """币种人话：xyz:SPCX → SPCX（xyz 市场）；BTC/ETH 中文名；其余原样。"""
    c = str(coin or "")
    if ":" in c:
        venue, code = c.split(":", 1)
        return f"{code}（{venue} 市场）"
    return _COIN_CN.get(c, c)

def _pnl_word(x):
    if x is None: return "盈亏未知"
    return f"{'浮盈' if x >= 0 else '浮亏'} {_usd(abs(x))}"

def format_hourly(d):
    """d: dict，字段见 design/digest-template.md；缺失板块自动省略。"""
    lines = [f"🌲 森林时钟 · {d['time']}", "", "【价格】"]
    for a in d.get("assets", []):
        lines.append(f"{a['name']} {a['price']:,.0f} 美元")
        ch = f"  今天 {_pct(a.get('day_pct'))}"
        if a.get("hour_pct") is not None:
            ch += f" · 上个小时 {_pct(a['hour_pct'])}"
            if a.get("hour_from") is not None:
                ch += f"（从 {a['hour_from']:,.0f} {'涨上来' if a['hour_pct']>=0 else '跌下来'}）"
        lines.append(ch)
        if a.get("levels"):
            lines.append("  关口：" + " · ".join(a["levels"]))
    if d.get("analysis"):
        lines.append(f"分析：{d['analysis']}")
    if d.get("situation"):
        lines += ["", "【现在什么情况】", d["situation"]]
    if d.get("outlook"):
        o = d["outlook"]
        lines += ["", "【接下来怎么看】",
                  f"1 小时：{o['hour']}", f"15 天：{o['long']}"]
        if o.get("change"):
            lines.append(f"判断变化：{o['change']}")
        if o.get("advice"):
            lines.append(f"建议：{o['advice']}")
    if d.get("account"):
        a = d["account"]
        lines += ["", "【我的仓位】",
                  f"模拟账户{'小亏' if a['pnl']<0 else '小赚'} {_usd(abs(a['pnl']))}"
                  + (f"（上个小时{'亏' if a['pnl_prev']<0 else '赚'} {_usd(abs(a['pnl_prev']))}）"
                     if a.get("pnl_prev") is not None else "")]
        if a.get("warn"):
            lines.append(f"留意：{a['warn']}")
    if d.get("whales"):
        lines += ["", "【巨鲸在做什么】"]
        for w in d["whales"]:
            if not w.get("positions"):
                lines.append(f"{w['name']} 没有持仓")
                continue
            line = f"{w['name']} {w['summary']} · {_pnl_word(w.get('pnl'))}"
            if w.get("pnl_prev") is not None and w.get("pnl") is not None:
                diff = w["pnl"] - w["pnl_prev"]
                line += f"（上个小时 {_usd(abs(w['pnl_prev']))}，{'多赚' if diff>=0 else '少赚'} {_usd(abs(diff))}）"
            lines.append(line)
            if w.get("action"):
                lines.append(f"  这个小时：{w['action']}")
    if d.get("stocks"):
        s = d["stocks"]
        lines += ["", "【关注的股票】",
                  f"最强 {s['best']} · 最弱 {s['worst']}"]
    return "\n".join(lines)

VERBS = {"open": "开仓", "add": "加仓", "reduce": "减仓",
         "close": "平仓", "reverse": "反转", "hold": "持仓"}

def format_whale_change(e):
    """巨鲸仓位变动：一个准确动词+收益必算。"""
    verb = VERBS[e["kind"]]
    lines = [f"🐋 {e['whale']} · {verb}",
             f"币种：{_coin_name(e['coin'])}{'做多' if e['side']=='long' else '做空'}",
             f"数量：{_qty(e['qty'])} 个（约 {_usd(e.get('notional'))}）"]
    if e.get("entry_px") is not None:
        t = f"（{e['entry_time']} 开仓）" if e.get("entry_time") else ""
        lines.append(f"开仓价：{e['entry_px']:,.2f} 美元{t}")
    if e["kind"] in ("close", "reduce") and e.get("exit_px") is not None:
        lines.append(f"{'平仓' if e['kind']=='close' else '减仓'}价：{e['exit_px']:,.2f} 美元")
    if e["kind"] == "add" and e.get("add_count"):
        lines.append(f"第 {e['add_count']} 次加仓，累计 {_qty(e['total_qty'])} 个，均价 {e['avg_px']:,.2f} 美元")
    pnl = e.get("realized_pnl", e.get("floating_pnl"))
    if pnl is not None:
        tag = "这笔收益" if e["kind"] in ("close", "reduce") else "当前浮盈亏"
        est = "（预估）" if e.get("estimated") else ""
        lines.append(f"{tag}：约{'赚' if pnl>=0 else '亏'} {_usd(abs(pnl))}{est}")
    if e.get("now"):
        lines.append(f"它现在：{e['now']}")
    return "\n".join(lines)

def format_alert(kind, title, rows):
    icons = {"sharp": "⚠️", "news": "📰", "chain": "🔗",
             "level": "🎯", "drawdown": "⚠️", "system": "🔧"}
    return "\n".join([f"{icons.get(kind,'ℹ️')} {title}"] + rows)
