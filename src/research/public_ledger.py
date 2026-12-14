"""公开数据记账层（阶段 8 子项 1，核心模型不开源，只进私有仓）。

定位：把公开可得数据源逐个接入并**落盘记账**，积累为长期序列，供事件层、
波动模型与 AI 复盘使用。记账幂等（同日同系列重复采集只保留一行）。

数据源（全部免钥或可选钥，失败只记状态、绝不伪造）：
- DefiLlama 稳定币总供应（https://stablecoins.llama.fi/stablecoincharts/*，免钥）
- FRED 宏观（fredgraph.csv 免钥下载）：DGS10/T10Y2Y/CPIAUCSL/UNRATE/FEDFUNDS/DTWEXBGS/VIXCLS
- ETF 资金流：SoSoValue（需 TB_SOSO_KEY，无钥跳过）/ Farside 页面表（可能 403）
链上大额与巨鲸持仓已由 chainwatch / WhaleHistory 记账，本层不重复采集。
"""
from __future__ import annotations

import csv
import io
import json
import re
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser

_UA = {"User-Agent": "Mozilla/5.0 (compatible; ForestClock/1.0)"}
_UA_FRED = {"User-Agent": "curl/8.5.0"}  # 实测：FRED fredgraph 对浏览器 UA 读超时、curl UA 正常
FRED_SERIES = ["DGS10", "T10Y2Y", "CPIAUCSL", "UNRATE", "FEDFUNDS", "DTWEXBGS", "VIXCLS"]
# 单币种端点 /stablecoincharts/{id} 实测 404、/stablecoin/{id} 为 22MB 全量详情不经济，故只记总量序列
STABLECOIN_SERIES = {"all": ("stablecoin_total", "https://stablecoins.llama.fi/stablecoincharts/all")}


# ---------------- 纯解析器（可单测，无网络） ----------------
def parse_defillama(text: str) -> list[tuple[str, float]]:
    """DefiLlama stablecoincharts JSON -> [(YYYY-MM-DD, peggedUSD)]。"""
    out = []
    for row in json.loads(text or "[]"):
        try:
            ts = int(row.get("date") or 0)
            usd = float((row.get("totalCirculatingUSD") or {}).get("peggedUSD"))
        except (TypeError, ValueError, AttributeError):
            continue
        if ts > 0:
            out.append((datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat(), usd))
    return out


def parse_fred_csv(text: str, series: str) -> list[tuple[str, float]]:
    """FRED fredgraph.csv -> [(YYYY-MM-DD, value)]，缺失点 '.' 跳过。"""
    out = []
    for row in csv.DictReader(io.StringIO(text or "")):
        day = (row.get("observation_date") or "").strip()
        val = (row.get(series) or "").strip()
        if not day or val in ("", "."):
            continue
        try:
            out.append((day, float(val)))
        except ValueError:
            continue
    return out


class _TableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def _money_m(cell: str) -> float | None:
    """Farside 金额格：'(123.4)' 为负、'$1,234.5' 千分位、'-' 缺失。单位：百万美元。"""
    t = (cell or "").replace("$", "").replace(",", "").strip()
    if t in ("", "-", "—"):
        return None
    neg = t.startswith("(") and t.endswith(")")
    try:
        v = float(t.strip("()"))
    except ValueError:
        return None
    return -v if neg else v


def _parse_day(s: str) -> str | None:
    s = (s or "").strip()
    for fmt in ("%d %b %Y", "%b %d, %Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_farside_html(text: str) -> list[tuple[str, float]]:
    """Farside BTC ETF 流量页表格 -> [(day, 总净流入百万美元)]。表头含 Total 的表为准。"""
    p = _TableParser()
    p.feed(text or "")
    out = []
    for row in p.rows:
        day = _parse_day(row[0]) if row else None
        if not day or len(row) < 3:
            continue
        total = _money_m(row[-1])
        if total is not None:
            out.append((day, total))
    return out


def parse_sosovalue(payload) -> list[tuple[str, float]]:
    """SoSoValue ETF 历史时序 -> [(day, 总净流入美元)]。容忍常见包装形状，找不到返回 []。"""
    candidates: list = []
    stack = [payload]
    while stack:
        cur = stack.pop()
        if isinstance(cur, list) and cur and isinstance(cur[0], dict):
            candidates.append(cur)
        elif isinstance(cur, dict):
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    for cand in candidates:
        rows = []
        for r in cand:
            day = _parse_day(str(r.get("date") or r.get("time") or r.get("timestamp") or ""))
            val = r.get("totalNetInflow", r.get("total_net_inflow", r.get("netInflow", r.get("totalFlow"))))
            if day and val is not None:
                try:
                    rows.append((day, float(val)))
                except (TypeError, ValueError):
                    continue
        if rows:
            return rows
    return []


# ---------------- 记账本 ----------------
class PublicLedger:
    """公开序列账本：public_series（幂等 upsert）+ public_fetch_log（每次采集留痕）。"""

    def __init__(self, db):
        self.db = db
        with self.db.lock:
            self.db.c.execute(
                "CREATE TABLE IF NOT EXISTS public_series("
                "source TEXT NOT NULL, series TEXT NOT NULL, day TEXT NOT NULL, value REAL,"
                " PRIMARY KEY(source, series, day))")
            self.db.c.execute(
                "CREATE TABLE IF NOT EXISTS public_fetch_log("
                "source TEXT NOT NULL, ts INTEGER NOT NULL, ok INTEGER NOT NULL, detail TEXT)")
            self.db.c.execute("CREATE INDEX IF NOT EXISTS idx_public_series ON public_series(source, series, day)")

    def upsert_many(self, source: str, series: str, rows) -> int:
        clean = [(d, float(v)) for d, v in (rows or []) if d and v is not None]
        if not clean:
            return 0
        with self.db.lock:
            self.db.c.executemany(
                "INSERT INTO public_series(source, series, day, value) VALUES(?,?,?,?)"
                " ON CONFLICT(source, series, day) DO UPDATE SET value=excluded.value",
                [(source, series, d, v) for d, v in clean])
        return len(clean)

    def series(self, source: str, series: str, n: int = 365):
        with self.db.lock:
            cur = self.db.c.execute(
                "SELECT day, value FROM public_series WHERE source=? AND series=? ORDER BY day DESC LIMIT ?",
                (source, series, int(n)))
            rows = cur.fetchall()
        return [(d, v) for d, v in reversed(rows)]

    def latest(self, source: str, series: str):
        rows = self.series(source, series, 1)
        return rows[0] if rows else None

    def record_fetch(self, source: str, ok: bool, detail: str = "") -> None:
        with self.db.lock:
            self.db.c.execute("INSERT INTO public_fetch_log(source, ts, ok, detail) VALUES(?,?,?,?)",
                              (source, int(datetime.now(timezone.utc).timestamp()), 1 if ok else 0, str(detail)[:300]))

    def status(self) -> dict:
        with self.db.lock:
            logs = self.db.c.execute(
                "SELECT source, MAX(ts), SUM(ok) FROM public_fetch_log GROUP BY source").fetchall()
            counts = self.db.c.execute(
                "SELECT source, series, COUNT(*), MAX(day) FROM public_series GROUP BY source, series").fetchall()
        out = {}
        for src, ts, ok_n in logs:
            out[src] = {"last_fetch_ts": ts, "ok_fetches": ok_n, "series": {}}
        for src, ser, n, last_day in counts:
            out.setdefault(src, {"last_fetch_ts": None, "ok_fetches": 0, "series": {}})["series"][ser] = {
                "points": n, "last_day": last_day, "last_value": (self.latest(src, ser) or (None, None))[1]}
        return out

    def due(self, source: str, interval_s: int = 20 * 3600) -> bool:
        """该源上次成功采集是否已超过间隔（无成功记录则到期）。"""
        with self.db.lock:
            row = self.db.c.execute(
                "SELECT MAX(ts) FROM public_fetch_log WHERE source=? AND ok=1", (source,)).fetchone()
        last = row[0] if row else None
        return last is None or (datetime.now(timezone.utc).timestamp() - last) > interval_s


# ---------------- 采集器（薄 HTTP 层，失败只记状态） ----------------
def _get(url: str, timeout: float = 25.0, headers=None) -> str:
    req = urllib.request.Request(url, headers=headers or _UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def collect_defillama(ledger: PublicLedger) -> dict:
    total_points = 0
    for key, (series, url) in STABLECOIN_SERIES.items():
        rows = parse_defillama(_get(url))[-800:]  # 近 800 天足够，账本幂等可重复
        total_points += ledger.upsert_many("defillama", series, rows)
    ledger.record_fetch("defillama", True, f"points={total_points}")
    return {"points": total_points}


def collect_fred(ledger: PublicLedger) -> dict:
    total_points = 0
    errs = []
    for sid in FRED_SERIES:
        try:
            rows = parse_fred_csv(_get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}", timeout=45, headers=_UA_FRED), sid)[-800:]
            total_points += ledger.upsert_many("fred", sid.lower(), rows)
        except Exception as e:
            errs.append(f"{sid}:{type(e).__name__}")
    if total_points:
        ledger.record_fetch("fred", True, f"points={total_points} errs={';'.join(errs)}"[:300])
        return {"points": total_points, "errors": errs}
    raise RuntimeError(";".join(errs) or "fred:no_points")


def collect_etf_flows(ledger: PublicLedger, soso_key: str = "") -> dict:
    """ETF 资金流：优先 SoSoValue（有钥），否则 Farside 页面。任一失败记状态不伪造。"""
    errors = []
    if soso_key:
        try:
            payload = json.loads(_get("https://api.sosovalue.com/openapi/etf_history?symbol=BTC&token=" + soso_key))
            rows = parse_sosovalue(payload)
            if rows:
                n = ledger.upsert_many("sosovalue", "btc_etf_netflow_usd", rows)
                ledger.record_fetch("sosovalue", True, f"points={n}")
                return {"source": "sosovalue", "points": n}
            errors.append("sosovalue:empty_parse")
        except Exception as e:
            errors.append(f"sosovalue:{type(e).__name__}")
    try:
        rows = parse_farside_html(_get("https://farside.co.uk/btc-etf-flow-all-data/"))
        if rows:
            n = ledger.upsert_many("farside", "btc_etf_netflow_usdm", rows)
            ledger.record_fetch("farside", True, f"points={n}")
            return {"source": "farside", "points": n}
        errors.append("farside:empty_parse")
    except Exception as e:
        errors.append(f"farside:{type(e).__name__}")
    ledger.record_fetch("etf_flows", False, ";".join(errors))
    return {"source": None, "error": ";".join(errors)}


def collect_all(ledger: PublicLedger, soso_key: str = "") -> dict:
    """三源依次采集，单源失败不影响其余；返回每源结果（成功点数或错误类）。"""
    out = {}
    for name, fn in (("defillama", lambda: collect_defillama(ledger)),
                     ("fred", lambda: collect_fred(ledger)),
                     ("etf_flows", lambda: collect_etf_flows(ledger, soso_key))):
        try:
            out[name] = fn()
        except Exception as e:
            try:
                ledger.record_fetch(name, False, f"{type(e).__name__}: {e}"[:200])
            except Exception:
                pass
            out[name] = {"error": f"{type(e).__name__}"}
    return out
