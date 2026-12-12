"""账户纯计算（阶段 1 拆分 1.3：从 dashboard_server.py 原样抽取，行为不变）。

position_lines / normalize_stock_list / compute_accounts 均为纯函数：
不读文件、不连网络，实时价通过 price_fn 注入；Engine 方法改为薄包装调用。
"""
from __future__ import annotations

import re


_SYM_RE = re.compile(r"^[A-Z0-9]{2,15}$")


def position_lines(pos_map, prices, zh: bool = True, stop_loss_u: float = -30.0, take_profit_u: float = 200.0) -> tuple[list[str], float]:
    """按短线/长线分行汇总各币种仓位方向与盈亏，附阈值标签；返回(行列表, 总盈亏)。"""
    total = 0.0
    out = []
    _names: list[str] = []
    for _k in pos_map:
        _n = str(_k).split("_")[0]
        if _n not in _names:
            _names.append(_n)
    for hz, label in (("short", "短线" if zh else "Short"), ("long", "长线" if zh else "Long")):
        segs = []
        for n in _names:
            pos = pos_map.get(f"{n}_{hz}")
            if not pos or not pos["side"]:
                segs.append(f"{n} {'空仓' if zh else 'flat'}")
                continue
            pr = (prices.get(pos["sym"]) or {}).get("price", pos["entry"])
            pnl = pos["side"] * pos["qty"] * (pr - pos["entry"])
            total += pnl
            tag = ""
            if pnl <= stop_loss_u:
                tag = " ❗触及止损预警" if zh else " ❗stop-loss alert"
            elif pnl >= take_profit_u:
                tag = " 🎯达止盈提醒" if zh else " 🎯take-profit alert"
            side = ("多" if zh else "L") if pos["side"] > 0 else ("空" if zh else "S")
            segs.append(f"{n} {side} ({pnl:+.1f}U{tag})")
        sep = " ｜ " if zh else " | "
        out.append((f"• {label}：" if zh else f"• {label}: ") + sep.join(segs))
    return out, total


def normalize_stock_list(lst, seed) -> list[str]:
    """当前关注股票列表（用户可增删；空则回退默认种子）。"""
    return [s for s in (str(x).strip().upper() for x in (lst or [])) if s] or list(seed)


def compute_accounts(data, price_fn) -> dict:
    """我的模拟账户：现货（只做多）+ 合约（多空 / 逐仓）。

    存储结构（my_positions.json）：
      {spot:{principal,cash,fee,positions:[]}, futures:{...}, equity_history:[...]}
    现货：cash↔币；权益 = cash + Σ qty*price。
    合约（逐仓）：开仓冻结保证金(=名义/杠杆)+手续费；权益 = cash + Σ(保证金 + 未实现盈亏)。
    总资产 = 现货权益 + 合约权益（统一钱包）。
    返回：{spot:{...}, futures:{...}, wallet:{spot_eq,fut_eq,total,principal,...}, history:[...]}
    """
    hist = data.get("equity_history") or []
    out = {"history": hist[-720:]}
    wallet = {"principal": 0.0, "equity": 0.0, "pnl": 0.0, "pnl_pct": None}
    for acct in ("spot", "futures"):
        a = data.get(acct) or {}
        principal = float(a.get("principal") or 0)
        cash = float(a.get("cash") or 0)
        fee = float(a.get("fee") if a.get("fee") is not None else 0.0005)
        positions, pos_val, upnl, tot_margin = [], 0.0, 0.0, 0.0
        for p in (a.get("positions") or []):
            try:
                sym = str(p.get("sym", "")).upper()
                if not _SYM_RE.match(sym):
                    continue
                side = 1 if int(p.get("side", 1)) >= 0 else -1
                qty = float(p.get("qty") or 0)
                entry = float(p.get("entry") or 0)
                lev = float(p.get("leverage") or 1)
                margin = float(p.get("margin") or 0)
                if qty <= 0 or entry <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            price = price_fn(sym)
            if acct == "spot":
                value = qty * price if price else qty * entry
                u = (price - entry) * qty if price else 0.0
                pos_val += value
                upnl += u
                positions.append({"id": p.get("id"), "sym": sym, "side": 1, "qty": qty, "entry": entry,
                                  "price": price, "leverage": 1, "margin": value, "value": value,
                                  "pnl": u, "pnl_pct": ((price / entry - 1) * 100 if price and entry else None),
                                  "liq": None, "ts": p.get("ts", 0)})
            else:
                margin = margin or (qty * entry / max(lev, 1))
                u = (price - entry) * qty * side if price else 0.0
                upnl += u
                tot_margin += margin
                liq = None
                if price and lev > 1:
                    liq = entry * (1 - 1 / lev) if side > 0 else entry * (1 + 1 / lev)
                positions.append({"id": p.get("id"), "sym": sym, "side": side, "qty": qty, "entry": entry,
                                  "price": price, "leverage": lev, "margin": margin, "value": qty * (price or entry),
                                  "pnl": u, "pnl_pct": (u / margin * 100 if margin else None),
                                  "liq": liq, "ts": p.get("ts", 0)})
        if acct == "spot":
            equity = cash + pos_val
        else:
            equity = cash + tot_margin + upnl
        pnl = equity - principal
        out[acct] = {"principal": principal, "cash": cash, "fee": fee, "equity": equity,
                     "pnl": pnl, "pnl_pct": (pnl / principal * 100 if principal else None),
                     "positions": positions, "upnl": upnl, "margin": tot_margin, "pos_value": pos_val}
        wallet["principal"] += principal
        wallet["equity"] += equity
    wallet["pnl"] = wallet["equity"] - wallet["principal"]
    wallet["pnl_pct"] = (wallet["pnl"] / wallet["principal"] * 100) if wallet["principal"] else None
    out["wallet"] = wallet
    return out
