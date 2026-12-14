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
            if w.get("unavailable"):
                lines.append(f"{w['name']} 持仓数据获取中"); continue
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
        lines.append(f"当前持仓：{e['now']}")
    return "\n".join(lines)

def format_alert(kind, title, rows):
    icons = {"sharp": "⚠️", "news": "📰", "chain": "🔗",
             "level": "🎯", "drawdown": "⚠️", "system": "🔧"}
    return "\n".join([f"{icons.get(kind,'ℹ️')} {title}"] + rows)

def format_whale_batch(label, changes, window_min=10):
    """同一巨鲸窗口内多笔操作合并成一条。changes: [{verb,coin,side,qty,usd,price,e}]。
    单笔时用 changes[0]["e"]（完整单笔事件 dict）走 format_whale_change。"""
    if len(changes) == 1:
        _e = changes[0].get("e")
        if _e is not None:
            return format_whale_change(_e)
        c = changes[0]
        return format_whale_change({"whale": label,
            "kind": {"开仓": "open", "加仓": "add", "减仓": "reduce", "平仓": "close", "反转": "reverse"}.get(c.get("verb") or "", "open"),
            "coin": c.get("coin", ""), "side": "long" if c.get("side") == "做多" else "short",
            "qty": c.get("qty") or 0, "notional": c.get("usd"), "entry_px": c.get("price")})
    lines = [f"🐋 {label} · {window_min}分钟内 {len(changes)} 笔操作", ""]
    total = 0
    for c in changes:
        usd = c.get("usd") or 0
        total += usd
        lines.append(f"{c.get('verb', '变动')} {_coin_name(c.get('coin', ''))}{c.get('side', '')}，约 {_usd(usd)}")
    lines += ["", f"合计约 {_usd(total)}"]
    return "\n".join(lines)

_WEEK_CN = ["一", "二", "三", "四", "五", "六", "日"]
_ET = "America/New_York"
_BJ = "Asia/Shanghai"
# 真空窗口（北京时间，2026-12-14 julian 定版口径，取代旧「ETF 买盘真空期」美股时段口径）：
# 周末全天 + 工作日 05:00-08:30 / 12:00-16:00 / 20:00-22:25。窗口按北京时间墙钟定义，全年固定不随 DST 漂移。
_VACUUM_BJ_WINDOWS = [(5 * 60, 8 * 60 + 30), (12 * 60, 16 * 60), (20 * 60, 22 * 60 + 25)]


def _et_now(now_ts=None):
    """当前美东时间（zoneinfo 自动处理 EST/EDT）。"""
    import datetime as _dt
    from zoneinfo import ZoneInfo
    if now_ts is None:
        return _dt.datetime.now(ZoneInfo(_ET))
    return _dt.datetime.fromtimestamp(now_ts, ZoneInfo(_ET))


def _fmt_gap(minutes):
    """时长人话：45 分钟 / 3 小时 20 分钟 / 2 天 5 小时。"""
    minutes = max(int(minutes), 0)
    if minutes < 60:
        return f"{minutes} 分钟"
    gh, gm = divmod(minutes, 60)
    if gh < 24:
        return f"{gh} 小时 {gm} 分钟" if gm else f"{gh} 小时"
    return f"{gh // 24} 天 {gh % 24} 小时" if gh % 24 else f"{gh // 24} 天"


def _vacuum_intervals(bj):
    """生成 bj 前后数日的真空窗口区间 [(起, 止)]（北京时间），首尾相接的区间合并（如周六+周日→周末）。"""
    import datetime as _dt
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(_BJ)
    raw = []
    today = bj.date()
    for off in range(-1, 9):
        day = today + _dt.timedelta(days=off)
        base = _dt.datetime(day.year, day.month, day.day, tzinfo=tz)
        if day.weekday() >= 5:  # 周六/周日全天
            raw.append((base, base + _dt.timedelta(days=1)))
        else:
            for s_min, e_min in _VACUUM_BJ_WINDOWS:
                raw.append((base + _dt.timedelta(minutes=s_min),
                            base + _dt.timedelta(minutes=e_min)))
    raw.sort()
    merged = []
    for s, e in raw:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def _vacuum_rng(s, e):
    """窗口区间的人话标签：同日→08:30-12:00；整周末→周末；跨日→月日时分范围。"""
    import datetime as _dt
    if e - s == _dt.timedelta(days=2) and s.weekday() == 5:
        return "周末"
    one = _dt.timedelta(days=1)
    if s.date() == e.date() or (e - s <= one and e.hour == 0 and e.minute == 0
                                 and s.date() == e.date() - one):
        return f"{s.strftime('%H:%M')}-{e.strftime('%H:%M')}"
    return f"{s.strftime('%m月%d日 %H:%M')}至{e.strftime('%m月%d日 %H:%M')}"


def market_clock(now_ts=None):
    """返回 [双时区行, 真空窗口行]（list[str]），作为抬头第二、三行（标题在 format 里生成）。

    口径（2026-12-14 julian 定版）：真空窗口 = 北京时间周末全天 + 工作日 05:00-08:30 / 12:00-16:00 / 20:00-22:25；
    窗口中报距结束多久 + 距下个窗口多久，窗口外报距下个真空窗口多久。
    双时区只在抬头第二行出现一次，节内不重复。
    """
    from zoneinfo import ZoneInfo
    et = _et_now(now_ts)
    bj = et.astimezone(ZoneInfo(_BJ))
    bj_wd = "周" + _WEEK_CN[bj.weekday()]
    et_wd = "周" + _WEEK_CN[et.weekday()]
    intervals = _vacuum_intervals(bj)
    cur = next(((s, e) for s, e in intervals if s <= bj < e), None)
    nxt = next(((s, e) for s, e in intervals if s > bj), None)
    if cur is not None:
        line2 = f"真空窗口中（{_vacuum_rng(cur[0], cur[1])}），距窗口结束 {_fmt_gap((cur[1] - bj).total_seconds() // 60)}"
    elif nxt is not None:
        line2 = f"距下个真空窗口 {_vacuum_rng(nxt[0], nxt[1])}，距开始 {_fmt_gap((nxt[0] - bj).total_seconds() // 60)}"
    else:
        line2 = "真空窗口：无下个窗口"
    if cur is not None and nxt is not None:
        line2 += f"\n下个真空窗口 {_vacuum_rng(nxt[0], nxt[1])}，距开始 {_fmt_gap((nxt[0] - bj).total_seconds() // 60)}"
    line1 = (f"北京时间 {bj.month}月{bj.day}日 {bj_wd} {bj.strftime('%H:%M')}"
             f" / 美东 {et.month}月{et.day}日 {et_wd} {et.strftime('%H:%M')}")
    return [line1, line2]


def format_hourly_v4(d):
    """整点汇报第四版（julian 定版 2026-12-12，抬头顺序 2026-12-14 二次修正）。

    行序固定（1-6 不许换序、不许插别的东西）：
        1. 🌲 森林时钟 · 12月14日 12:00
        2. 北京时间 12月14日 周一 12:00 / 美东 12月13日 周日 23:00
        3. 森林里今天有点风，树叶沙沙响。
        4. （空行）
        5. 【时间窗口】 + 真空窗口行（窗口中/距结束，或下个窗口/距开始）
        6. （空行）再进【价格】等其余各节
    双时区只在第 2 行出现一次，开场白只出现一次，其余各节不缩减。

    d: date, btc, eth, analysis(可空), notices[], outlook_1h, outlook_15d,
       advice, whales[{label,positions,floating,prev_floating,action}], stocks_up, stocks_down,
       market_clock(双时区行 + 真空窗口行), opener
    """
    L = [f"🌲 森林时钟 · {d['date']}"]
    _mc = d.get("market_clock") or []
    if isinstance(_mc, str):
        _mc = [_mc]
    if len(_mc) >= 1:
        L.append(_mc[0])
    if d.get("opener"):
        L.append(d["opener"])
    if len(_mc) > 1:
        L += ["", "【时间窗口】", *[ln for ln in _mc[1].split("\n") if ln.strip()]]
    L += ["", "【价格】",
         f"比特币 {d['btc']:,.0f} 美元", f"以太坊 {d['eth']:,.0f} 美元"]
    if d.get("analysis"):
        L.append(f"分析：{d['analysis']}")
    if d.get("notices"):
        L += ["", "【近期通知】", " ".join(d["notices"])]
    L += ["", "【接下来怎么看】", f"1 小时：{d['outlook_1h']}",
          f"15 天：{d['outlook_15d']}", f"建议：{d['advice']}", "", "【巨鲸在做什么】"]
    for w in d.get("whales", []):
        if w.get("unavailable"):
            L.append(f"{w['label']} 持仓数据获取中"); continue
        if not w.get("positions"):
            L.append(f"{w['label']} 没有持仓"); continue
        f = w["floating"]; word = "浮盈" if f >= 0 else "浮亏"
        line = f"{w['label']} {w['positions']} · {word} {abs(f)/10000:.0f} 万美元"
        if w.get("prev_floating") is not None:
            diff = f - w["prev_floating"]
            if f >= 0:
                change = f"浮盈{'增加' if diff>=0 else '减少'} {abs(diff)/10000:.0f} 万"
            else:
                change = f"浮亏{'缩小' if diff>=0 else '扩大'} {abs(diff)/10000:.0f} 万"
            line += f"（上个小时 {abs(w['prev_floating'])/10000:.0f} 万，{change}）"
        L.append(line)
        # 优先 BTC 然后 ETH：方向+均价+浮盈亏；其他项目只报仓数
        _rank = {"BTC": 0, "ETH": 1}
        def _val(p):
            return p.get("value") if p.get("value") is not None else (p.get("notional") or 0)
        def _entry(p):
            return p.get("entry") or p.get("entry_px") or p.get("open_avg_px")
        def _upnl(p):
            if p.get("upnl") is not None:
                return p.get("upnl")
            try:
                return float(p.get("szi") or 0) * ((p.get("entry_px") or 0) - (p.get("mark_px") or 0)) * -1
            except Exception:
                return 0
        _ps = sorted(w.get("pos_items") or [], key=lambda p: (_rank.get(p.get("coin"), 2), -abs(_val(p))))
        for p in _ps[:2]:
            if p.get("coin") not in _rank:
                continue
            _d = {"多": "做多", "空": "做空", "long": "做多", "short": "做空"}.get(p.get("side") or "", p.get("side") or "")
            _e = _entry(p)
            _mid = f"{_d}，均价 {_e:,.0f} 美元" if _e else _d
            _u = _upnl(p)
            L.append(f"  {_coin_name(p.get('coin'))} {_mid}，{'浮盈' if _u >= 0 else '浮亏'} {abs(_u)/10000:.0f} 万")
        _rest = [p for p in (w.get("pos_items") or []) if p.get("coin") not in _rank]
        if _rest:
            L.append(f"  其他 {len(_rest)} 个币种持仓（合计约 {sum(abs(_val(p)) for p in _rest)/10000:,.0f} 万美元）")
        if w.get("action"):
            L.append(f"  这个小时：{w['action']}")
    if d.get("stocks_up") or d.get("stocks_down"):
        L += ["", "【关注的股票】",
              f"涨幅：{d.get('stocks_up','')} · 降幅：{d.get('stocks_down','')}"]
    return "\n".join(L)

def format_weekly_report(w):
    """每周战报：上周预测成绩 + 巨鲸盈亏排行（金额 realized 口径）。"""
    lines = [f"🌲 森林时钟 · 周报（{w['week_label']}）", "",
             f"上周预测对了 {w['pred_hit']} 次，错了 {w['pred_n'] - w['pred_hit']} 次（已结算 {w['pred_n']} 次）。",
             "", "【巨鲸上周盈亏排行】"]
    if not w.get("whales"):
        lines.append("上周没有巨鲸平仓记录。")
    for i, (label, pnl) in enumerate(w.get("whales") or [], 1):
        lines.append(f"{i}. {label} {'赚' if pnl >= 0 else '亏'} {_usd(abs(pnl))}")
    return "\n".join(lines)
