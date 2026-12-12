"""券商模拟盘只读同步（阶段 5 子项 4）：通用 GET 适配器，无下单路径。

未指定具体券商前不臆测其私有接口：通过环境变量配置一个只读 JSON 端点
（`TB_BROKER_SYNC_URL`，可选 `TB_BROKER_SYNC_TOKEN` 作 Bearer），本模块只发 GET，
按约定契约归一化持仓后供风险面板分开标注展示。未配置时默认禁用；
拉取失败返回 ok=False + 上次成功缓存（由 Engine 层处理 stale），绝不抛错阻断看板；
本模块不存在任何 POST/下单调用。

端点契约（JSON）：对象含 `positions` 数组（或顶层直接为数组），每项至少含
`sym`/`symbol`、`qty`/`size`，可选 `side`/`direction`（1/-1 或 LONG/SHORT/多/空）、
`entry`/`entry_px`/`avg_px`、`leverage`、`margin`；顶层可选 `account_value`、`cash`、`as_of`。
"""
from __future__ import annotations

import json
import time
import urllib.request


def _get_json(url: str, token: str | None = None, timeout: float = 10.0):
    headers = {"Accept": "application/json", "User-Agent": "ForestClock/broker-sync"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _norm_side(p: dict, qty_signed: float) -> int:
    v = p.get("side", p.get("direction"))
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return 1 if v >= 0 else -1
    s = str(v or "").strip().lower()
    if s in ("long", "buy", "多", "做多", "1", "+1"):
        return 1
    if s in ("short", "sell", "空", "做空", "-1"):
        return -1
    return -1 if qty_signed < 0 else 1


def normalize_positions(payload) -> dict:
    """把端点原始 JSON 归一化为统一持仓列表（纯函数）。"""
    raw_list = payload if isinstance(payload, list) else ((payload or {}).get("positions") or [])
    out = []
    for p in raw_list if isinstance(raw_list, list) else []:
        if not isinstance(p, dict):
            continue
        sym = str(p.get("sym") or p.get("symbol") or "").strip().upper()
        try:
            qty_signed = float(p.get("qty", p.get("size", p.get("amount", 0))) or 0)
            entry = float(p.get("entry", p.get("entry_px", p.get("avg_px", 0))) or 0)
        except (TypeError, ValueError):
            continue
        if not sym or qty_signed == 0:
            continue
        lev = p.get("leverage")
        margin = p.get("margin")
        try:
            lev = float(lev) if lev is not None else None
        except (TypeError, ValueError):
            lev = None
        try:
            margin = float(margin) if margin is not None else None
        except (TypeError, ValueError):
            margin = None
        out.append({
            "sym": sym, "side": _norm_side(p, qty_signed), "qty": abs(qty_signed),
            "entry": entry, "leverage": lev, "margin": margin,
        })
    top = payload if isinstance(payload, dict) else {}
    return {
        "positions": out,
        "account_value": top.get("account_value"),
        "cash": top.get("cash"),
        "broker_as_of": top.get("as_of"),
    }


def fetch_broker_positions(url: str, token: str | None = None, fetcher=None) -> dict:
    """GET 拉取并归一化；失败返回 ok=False（不抛错）。只发 GET，无任何下单路径。"""
    fetcher = fetcher or _get_json
    base = {"ok": False, "configured": True, "positions": [], "fetched_at": time.time(), "error": None}
    if not url or not str(url).startswith(("http://", "https://")):
        return {**base, "configured": False, "error": "未配置券商同步 URL（TB_BROKER_SYNC_URL）"}
    try:
        payload = fetcher(url, token) if token else fetcher(url)
        norm = normalize_positions(payload)
        return {**base, "ok": True, **norm}
    except Exception as exc:
        return {**base, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
