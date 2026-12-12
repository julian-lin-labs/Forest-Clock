"""美股基本面快照（阶段 5 子项 3）：数据源 SEC EDGAR companyfacts（公开、无需密钥）。

口径与缺口（如实标注，不编造）：
- 取数：`company_tickers.json` 映射代码→CIK，再拉 `companyfacts/CIK##########.json` 的
  us-gaap/dei 事实；年报字段取最近一份 10-K（按 filed 日期选最新），另给最近一季营收。
- 估算字段：市值 = 最新股本 × 传入价格；PE = 价格 / 年报摊薄 EPS（非 TTM），仅 EPS>0 时给。
- 下次财报日：SEC 无前瞻财报日历，恒为 null 并写入 gaps（不臆测）。
- 非 SEC 备案代码（如部分 ADR/场外）映射不到 CIK → ok=False + error，不编造数字。
失败一律返回 ok=False 的字典，绝不抛错阻断看板。
"""
from __future__ import annotations

import json
import os
import time
import urllib.request

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
USER_AGENT = os.environ.get("TB_SEC_USER_AGENT", "ForestClock/2.1 (local research dashboard)")

_REVENUE = ["RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet", "Revenues"]
_NET_INCOME = ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"]
_OP_CF = ["NetCashProvidedByUsedInOperatingActivities"]
_EPS_DILUTED = ["EarningsPerShareDiluted"]

_ticker_cache: dict = {"ts": 0.0, "map": {}}
_TICKER_TTL_SEC = 86400


def _get_json(url: str, timeout: float = 15.0):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _cik_map(fetcher) -> dict:
    now = time.time()
    if _ticker_cache["map"] and now - _ticker_cache["ts"] < _TICKER_TTL_SEC:
        return _ticker_cache["map"]
    raw = fetcher(SEC_TICKERS_URL)
    items = raw.values() if isinstance(raw, dict) else raw
    m = {}
    for it in items or []:
        t = str(it.get("ticker") or "").upper()
        if t and it.get("cik_str"):
            m[t] = int(it["cik_str"])
    _ticker_cache.update(ts=now, map=m)
    return m


def _latest(entries: list, forms: set | None = None):
    cand = [e for e in entries if not forms or e.get("form") in forms] or list(entries)
    if not cand:
        return None
    e = max(cand, key=lambda x: ((x.get("filed") or ""), (x.get("end") or "")))
    return {"value": e.get("val"), "period_end": e.get("end"), "filed": e.get("filed"), "form": e.get("form")}


def _single_quarter(gaap: dict, concepts: list[str]):
    """10-Q 多为年初至今(YTD)累计口径：单季 = 本期YTD − 上一期YTD（同财年内按期末日排序相邻相减）。

    无上一期（Q1）时 YTD 本身即单季。返回含 basis/ytd_value 备查；营收单季 ≤0 时调用方应弃用（见 parse_snapshot）。
    """
    # 先按概念取各自最新 10-Q，再在概念间按 filed 取最新（与年报同一跨概念规则）
    best_entries = None
    best_filed = ""
    for c in concepts:
        node = gaap.get(c) or {}
        for unit_key in ("USD", "USD/shares"):
            entries = (node.get("units") or {}).get(unit_key)
            if not entries:
                continue
            qs = [e for e in entries if e.get("form") == "10-Q"]
            if not qs:
                continue
            latest_filed = max((e.get("filed") or "") for e in qs)
            if latest_filed > best_filed:
                best_filed, best_entries = latest_filed, entries
    if not best_entries:
        return None
    qs = sorted((e for e in best_entries if e.get("form") == "10-Q"),
                key=lambda x: (x.get("end") or "", x.get("filed") or ""))
    # 同一期末日可能同时有单季条目与 YTD 累计条目（及更正申报）：先取 filed 最新，
    # 再优先区间最长者（YTD 累计），避免把单季条目再减一次前值。
    by_end: dict[str, dict] = {}
    for e in qs:
        k = e.get("end") or ""
        cur = by_end.get(k)
        if cur is None or (e.get("filed") or "") > (cur.get("filed") or "") or (
                (e.get("filed") or "") == (cur.get("filed") or "")
                and (e.get("start") or "9999") < (cur.get("start") or "9999")):
            by_end[k] = e
    periods = [by_end[k] for k in sorted(by_end)]
    latest = periods[-1]
    prior = None
    if len(periods) > 1:
        cand = periods[-2]
        if cand.get("fy") == latest.get("fy"):
            prior = cand
    out = {"value": latest.get("val"), "period_end": latest.get("end"), "filed": latest.get("filed"),
           "form": latest.get("form"), "basis": "ytd_as_reported", "ytd_value": latest.get("val")}
    if prior is not None and latest.get("val") is not None and prior.get("val") is not None:
        out["value"] = latest["val"] - prior["val"]
        out["basis"] = "single_quarter_ytd_diff"
        out["prior_ytd_value"] = prior["val"]
        out["prior_period_end"] = prior.get("end")
    return out


def _fact(ns: dict, concepts: list[str], forms: set | None = None):
    """跨候选概念取 filed 最新的一条（发行方会换标签：如 NVDA 营收近年用 Revenues 而非旧标签）。"""
    best = None
    for c in concepts:
        node = ns.get(c) or {}
        for unit_key in ("USD", "USD/shares", "shares"):
            entries = (node.get("units") or {}).get(unit_key)
            if not entries:
                continue
            cand = _latest(entries, forms)
            if cand and (best is None or (cand.get("filed") or "") > (best.get("filed") or "")):
                best = cand
    return best


def parse_snapshot(symbol: str, facts: dict, price: float | None = None) -> dict:
    """纯解析：companyfacts 字典 → 基本面快照（不联网）。"""
    all_facts = facts.get("facts") or {}
    gaap = all_facts.get("us-gaap") or {}
    dei = all_facts.get("dei") or {}
    annual = {
        "revenue": _fact(gaap, _REVENUE, {"10-K"}),
        "net_income": _fact(gaap, _NET_INCOME, {"10-K"}),
        "operating_cashflow": _fact(gaap, _OP_CF, {"10-K"}),
        "eps_diluted": _fact(gaap, _EPS_DILUTED, {"10-K"}),
    }
    latest_q = {
        "revenue_quarter": _single_quarter(gaap, _REVENUE),
        "net_income_quarter": _single_quarter(gaap, _NET_INCOME),
    }
    # 单季营收 sanity：≤0 视为口径异常弃用并留痕（防止累计口径误标或相减出负）
    rq = latest_q["revenue_quarter"]
    _rev_gaps: list[str] = []
    if rq is not None and rq.get("value") is not None and rq["value"] <= 0:
        _rev_gaps.append("最近一季营收由 YTD 累计相减得非正数，已弃用该值（ytd_value 备查）。")
        latest_q["revenue_quarter"] = None
    shares = _fact(dei, ["EntityCommonStockSharesOutstanding"]) or _fact(gaap, ["CommonStockSharesOutstanding"])
    market_cap = pe = None
    if shares and shares.get("value") and price:
        market_cap = shares["value"] * price
    eps = (annual.get("eps_diluted") or {}).get("value")
    if price and eps and eps > 0:
        pe = price / eps
    gaps = ["SEC 无前瞻财报日历：下次财报日不可得（next_earnings=null）。"] + _rev_gaps
    if annual["revenue"] is None:
        gaps.append("未找到年报营收事实（10-K）。")
    return {
        "symbol": symbol.upper(),
        "company": facts.get("entityName"),
        "annual": annual,
        "latest_quarter": latest_q,
        "shares_outstanding": shares,
        "price_used": price,
        "market_cap_est": market_cap,
        "pe_est_annual_eps": pe,
        "next_earnings": None,
        "gaps": gaps,
    }


def get_fundamentals(symbol: str, price: float | None = None, fetcher=None) -> dict:
    """拉取并解析单个代码的基本面快照；任何失败返回 ok=False 字典（不抛错）。"""
    fetcher = fetcher or _get_json
    sym = (symbol or "").strip().upper()
    base = {"symbol": sym, "ok": False, "fetched_at": time.time(),
            "source": "SEC EDGAR companyfacts (us-gaap/dei)", "error": None}
    try:
        cik = _cik_map(fetcher).get(sym)
        if not cik:
            return {**base, "error": "SEC ticker 映射无此代码（非 SEC 备案美股或代码不符）"}
        facts = fetcher(SEC_FACTS_URL.format(cik=cik))
        snap = parse_snapshot(sym, facts, price)
        snap.update(ok=True, fetched_at=base["fetched_at"], source=base["source"])
        return snap
    except Exception as exc:  # 网络/解析失败如实回错，绝不编造数字
        return {**base, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
