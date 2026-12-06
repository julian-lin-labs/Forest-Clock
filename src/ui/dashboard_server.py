from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from research.data_access import load_funding_payments_for_backtest, load_ohlcv_bars_for_backtest
from research.ledger import AdviceLedger
from research.news_loader import load_news_items
from research.news_pit import NewsItem, evaluate_news_alignment
from research.risk_budget import compute_recommended_leverage
from research.value_signals import AdviceCard, build_long_term_value_advice, build_short_medium_advice
from storage.layered_storage import StorageLayer


HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>TradingBox V1.1 · Research Copilot</title>
  <style>
    :root {
      --bg: #f6f8fc;
      --surface: #ffffff;
      --surface-soft: #eef2fa;
      --ink: #131314;
      --muted: #5f6368;
      --line: #e3e7ef;
      --accent: #1a73e8;
      --accent-soft: #e8f0fe;
      --good: #137333;
      --good-bg: #e6f4ea;
      --warn: #b06000;
      --warn-bg: #fef7e0;
      --bad: #c5221f;
      --bad-bg: #fce8e6;
      --radius-lg: 24px;
      --radius-md: 16px;
      --radius-pill: 999px;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", sans-serif;
      background: radial-gradient(circle at top left, #eef4ff 0%, var(--bg) 55%);
      color: var(--ink);
      line-height: 1.5;
    }
    .app {
      max-width: 1180px;
      margin: 0 auto;
      padding: 24px 20px 64px;
    }
    .topbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 20px;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    .orb {
      width: 34px;
      height: 34px;
      border-radius: 50%;
      background: linear-gradient(135deg, #4285f4, #9b72cb 65%, #d96570);
      box-shadow: 0 6px 20px rgba(66, 133, 244, 0.25);
    }
    .brand h1 { font-size: 18px; margin: 0; font-weight: 600; }
    .brand span { font-size: 12px; color: var(--muted); }
    .nav {
      display: inline-flex;
      background: var(--surface-soft);
      padding: 4px;
      border-radius: var(--radius-pill);
      gap: 4px;
    }
    .nav button {
      border: 0;
      background: transparent;
      color: var(--muted);
      padding: 8px 16px;
      border-radius: var(--radius-pill);
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
      transition: all 0.15s ease;
    }
    .nav button.active {
      background: var(--surface);
      color: var(--ink);
      box-shadow: 0 2px 8px rgba(0,0,0,0.06);
    }
    .controls {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius-md);
      padding: 12px 16px;
      margin-bottom: 20px;
    }
    .controls label { font-size: 12px; color: var(--muted); display: flex; align-items: center; gap: 6px; }
    .controls input, .controls select {
      border: 1px solid var(--line);
      border-radius: 10px;
      padding: 6px 10px;
      font-size: 13px;
      color: var(--ink);
      background: var(--bg);
    }
    .btn {
      border: 0;
      border-radius: var(--radius-pill);
      padding: 8px 16px;
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
      background: var(--accent);
      color: #fff;
    }
    .btn.secondary { background: var(--surface-soft); color: var(--ink); }
    .grid-2 {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
      gap: 16px;
    }
    .card {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius-lg);
      padding: 20px;
      box-shadow: 0 2px 12px rgba(19, 19, 20, 0.03);
    }
    .card-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 12px;
    }
    .badge {
      font-size: 12px;
      padding: 3px 10px;
      border-radius: var(--radius-pill);
      font-weight: 500;
    }
    .badge.long { background: var(--good-bg); color: var(--good); }
    .badge.flat { background: var(--surface-soft); color: var(--muted); }
    .badge.warn { background: var(--warn-bg); color: var(--warn); }
    .badge.bad { background: var(--bad-bg); color: var(--bad); }
    .metrics {
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 10px;
      margin: 14px 0;
    }
    .metric {
      background: var(--bg);
      border-radius: 14px;
      padding: 10px 12px;
    }
    .metric .k { font-size: 11px; color: var(--muted); }
    .metric .v { font-size: 15px; font-weight: 600; margin-top: 2px; }
    ul.reasons {
      margin: 10px 0 16px;
      padding-left: 18px;
      color: var(--muted);
      font-size: 13px;
    }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 10px 8px; border-bottom: 1px solid var(--line); }
    th { color: var(--muted); font-weight: 500; font-size: 12px; }
    .hidden { display: none; }
    .sim-box {
      margin-top: 14px;
      background: var(--bg);
      border-radius: var(--radius-md);
      padding: 14px;
      font-size: 13px;
      white-space: pre-wrap;
    }
  </style>
</head>
<body>
  <div class="app">
    <div class="topbar">
      <div class="brand">
        <div class="orb"></div>
        <div>
          <h1>TradingBox V1.1</h1>
          <span>Local PIT Research Copilot · 4-Factor Cost Guarded</span>
        </div>
      </div>
      <div class="nav" id="nav">
        <button class="active" data-view="overview">总览看板</button>
        <button data-view="ledger">复盘账本</button>
        <button data-view="sim">情景推演</button>
        <button data-view="news">数据与资讯</button>
      </div>
    </div>

    <div class="controls">
      <label>品种 <select id="symbol"><option value="ETHUSDT">ETHUSDT</option><option value="BTCUSDT">BTCUSDT</option></select></label>
      <label>PIT 截止时间 (UTC) <input id="asOf" type="text" value="2026-12-06T09:00:00Z" size="22" /></label>
      <label>账户净值 ($) <input id="equity" type="number" value="10000" step="500" style="width:96px" /></label>
      <label>单笔回撤预算 <input id="ddBudget" type="number" value="0.02" step="0.005" style="width:76px" /></label>
      <button class="btn" id="refreshBtn">刷新建议</button>
    </div>

    <section id="view-overview" class="grid-2"></section>

    <section id="view-ledger" class="card hidden">
      <div class="card-head">
        <strong>预判复盘账本（本地 DuckDB）</strong>
        <button class="btn secondary" id="reloadLedgerBtn">重新加载</button>
      </div>
      <div style="overflow-x:auto">
        <table>
          <thead>
            <tr>
              <th>ID</th><th>标的</th><th>周期</th><th>方向</th><th>杠杆</th><th>状态</th><th>净盈亏</th><th>归因</th>
            </tr>
          </thead>
          <tbody id="ledgerRows"></tbody>
        </table>
      </div>
    </section>

    <section id="view-sim" class="card hidden">
      <strong>情景推演（仅内存试算，不写入正式账本）</strong>
      <div class="controls" style="margin-top:12px;margin-bottom:0">
        <label>入场价 <input id="simEntry" type="number" value="3100" step="10" style="width:96px" /></label>
        <label>止损价 <input id="simStop" type="number" value="2945" step="10" style="width:96px" /></label>
        <label>周期 <select id="simHorizon"><option value="short_medium">short_medium</option><option value="long_term">long_term</option></select></label>
        <button class="btn" id="runSimBtn">计算风险杠杆</button>
      </div>
      <div class="sim-box" id="simOutput">调整参数后点击“计算风险杠杆”，查看四项摩擦成本扣减后的建议杠杆与风控依据。</div>
    </section>

    <section id="view-news" class="card hidden">
      <strong>PIT 资讯流（仅展示 available_at &lt;= as_of）</strong>
      <div id="newsList" style="margin-top:12px"></div>
    </section>
  </div>

  <script>
    const tabs = document.querySelectorAll('#nav button');
    const views = {
      overview: document.getElementById('view-overview'),
      ledger: document.getElementById('view-ledger'),
      sim: document.getElementById('view-sim'),
      news: document.getElementById('view-news'),
    };

    tabs.forEach(btn => btn.addEventListener('click', () => {
      tabs.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      Object.values(views).forEach(v => v.classList.add('hidden'));
      views[btn.dataset.view].classList.remove('hidden');
      if (btn.dataset.view === 'ledger') loadLedger();
      if (btn.dataset.view === 'news') loadOverview();
    }));

    function getParams() {
      return new URLSearchParams({
        symbol: document.getElementById('symbol').value,
        as_of: document.getElementById('asOf').value,
        equity: document.getElementById('equity').value,
        dd_budget: document.getElementById('ddBudget').value,
      });
    }

    function renderCard(c) {
      const badgeClass = c.side === 'long' ? 'badge long' : 'badge flat';
      const sideText = c.side === 'long' ? '做多建议' : '观望';
      const horizonText = c.horizon === 'long_term' ? '中长线价值' : '短中期节奏';
      return `
        <div class="card">
          <div class="card-head">
            <div><strong>${c.symbol}</strong> · <span style="color:var(--muted);font-size:13px">${horizonText}</span></div>
            <span class="${badgeClass}">${sideText} · ${c.leverage}x</span>
          </div>
          <div class="metrics">
            <div class="metric"><div class="k">建议买入区间</div><div class="v">${c.entry_low} ~ ${c.entry_high}</div></div>
            <div class="metric"><div class="k">目标价格区间</div><div class="v">${c.target_low} ~ ${c.target_high}</div></div>
            <div class="metric"><div class="k">失效止损价</div><div class="v">${c.stop_loss}</div></div>
            <div class="metric"><div class="k">预估4项成本率</div><div class="v">${(c.estimated_cost_rate * 100).toFixed(3)}%</div></div>
          </div>
          <ul class="reasons">${c.reasons.map(r => `<li>${r}</li>`).join('')}</ul>
          <button class="btn" onclick='recordCard(${JSON.stringify(c)})'>采纳并记入账本</button>
        </div>
      `;
    }

    async function loadOverview() {
      const res = await fetch('/api/advice?' + getParams().toString());
      const data = await res.json();
      if (data.warning && (!data.cards || !data.cards.length)) {
        views.overview.innerHTML = `<div class="card">${data.warning}</div>`;
      } else {
        views.overview.innerHTML = (data.cards || []).map(renderCard).join('');
      }
      const newsBox = document.getElementById('newsList');
      newsBox.innerHTML = (data.news && data.news.length) ? data.news.map(n => `
        <div style="padding:10px 0;border-bottom:1px solid var(--line)">
          <div><strong>${n.title}</strong> <span class="badge ${n.stance === 'aligned' ? 'long' : (n.stance === 'divergent' ? 'bad' : 'flat')}">${n.stance}</span></div>
          <div style="font-size:12px;color:var(--muted)">available_at: ${n.available_at} · ${n.note}</div>
        </div>
      `).join('') : '<div style="color:var(--muted)">当前 PIT 截止时间点下无可用资讯（已严格过滤未来信息）。</div>';
    }

    async function recordCard(card) {
      const res = await fetch('/api/ledger/record', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ card }),
      });
      const out = await res.json();
      alert('已记入账本: ' + out.advice_id);
    }

    async function loadLedger() {
      const res = await fetch('/api/ledger');
      const rows = await res.json();
      const tbody = document.getElementById('ledgerRows');
      tbody.innerHTML = rows.map(r => `
        <tr>
          <td>${r.advice_id}</td>
          <td>${r.symbol}</td>
          <td>${r.horizon}</td>
          <td>${r.side}</td>
          <td>${r.leverage}x</td>
          <td>${r.status}</td>
          <td>${r.net_pnl == null ? '-' : Number(r.net_pnl).toFixed(2)}</td>
          <td>${r.attribution || '-'}</td>
        </tr>
      `).join('') || '<tr><td colspan="8" style="color:var(--muted)">暂无账本记录</td></tr>';
    }

    document.getElementById('runSimBtn').addEventListener('click', async () => {
      const res = await fetch('/api/simulate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          entry_price: Number(document.getElementById('simEntry').value),
          stop_loss_price: Number(document.getElementById('simStop').value),
          horizon: document.getElementById('simHorizon').value,
          account_equity: Number(document.getElementById('equity').value),
          max_drawdown_pct: Number(document.getElementById('ddBudget').value),
        }),
      });
      const out = await res.json();
      document.getElementById('simOutput').textContent = JSON.stringify(out, null, 2);
    });

    document.getElementById('refreshBtn').addEventListener('click', loadOverview);
    document.getElementById('reloadLedgerBtn').addEventListener('click', loadLedger);
    loadOverview();
  </script>
</body>
</html>
"""


def _load_market_series(
    storage: StorageLayer, symbol: str, as_of: datetime
) -> tuple[list[float], list[float]]:
    bars = load_ohlcv_bars_for_backtest(storage, symbol, as_of)
    if not bars:
        return [], []

    closes = [b.close for b in bars]
    funding_payments = load_funding_payments_for_backtest(storage, symbol, as_of)
    funding_rates = [f.funding_rate for f in funding_payments] if funding_payments else [0.0]
    return closes, funding_rates


def _sample_news() -> list[NewsItem]:
    return [
        NewsItem(
            news_id="n_01",
            symbol="ETHUSDT",
            title="链上质押净流入回升，长线持仓地址增持",
            published_at=datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc),
            available_at=datetime(2026, 12, 5, 12, 5, tzinfo=timezone.utc),
            sentiment=0.45,
        ),
        NewsItem(
            news_id="n_02",
            symbol="BTCUSDT",
            title="宏观通胀数据公布前衍生品未平仓合约小幅回落",
            published_at=datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc),
            available_at=datetime(2026, 12, 6, 8, 10, tzinfo=timezone.utc),
            sentiment=-0.30,
        ),
        NewsItem(
            news_id="n_future",
            symbol="ETHUSDT",
            title="未来时刻快讯（不应出现在更早 PIT 视图中）",
            published_at=datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc),
            available_at=datetime(2026, 12, 6, 14, 5, tzinfo=timezone.utc),
            sentiment=0.80,
        ),
    ]


def _resolve_news_pool(news_source: str | None) -> list[NewsItem]:
    effective_source = news_source if news_source is not None else os.environ.get("TRADINGBOX_NEWS_SOURCE")
    if effective_source:
        return load_news_items(effective_source)
    return _sample_news()


def build_payload(
    storage: StorageLayer,
    symbol: str,
    as_of: datetime,
    equity: float,
    dd_budget: float,
    news_source: str | None = None,
) -> dict[str, Any]:
    closes, funding = _load_market_series(storage, symbol, as_of)

    if not closes:
        return {
            "cards": [],
            "news": [],
            "warning": f"{symbol} 在截止时间 {as_of.isoformat()} 之前没有可用的 Clean 层数据。",
        }

    lt_card = build_long_term_value_advice(
        symbol=symbol, closes=closes, funding_rates=funding, as_of=as_of
    )
    sm_card = build_short_medium_advice(
        symbol=symbol, closes=closes, latest_funding_rate=funding[-1], as_of=as_of
    )
    news_views = evaluate_news_alignment(
        items=_resolve_news_pool(news_source), signal_side=sm_card.side, as_of=as_of, symbol=symbol
    )

    cards_out = []
    for c in (sm_card, lt_card):
        entry_mid = (c.entry_low + c.entry_high) / 2.0
        lev_plan = compute_recommended_leverage(
            entry_price=entry_mid,
            stop_loss_price=c.stop_loss,
            horizon=c.horizon,
            account_equity=equity,
            max_drawdown_pct=dd_budget,
        )
        cards_out.append(
            {
                "symbol": c.symbol,
                "horizon": c.horizon,
                "side": c.side,
                "as_of": c.as_of.isoformat(),
                "entry_low": c.entry_low,
                "entry_high": c.entry_high,
                "target_low": c.target_low,
                "target_high": c.target_high,
                "stop_loss": c.stop_loss,
                "confidence": c.confidence,
                "model_version": c.model_version,
                "reasons": c.reasons,
                "leverage": lev_plan.recommended_leverage,
                "estimated_cost_rate": lev_plan.estimated_cost_rate,
            }
        )

    return {
        "cards": cards_out,
        "news": [
            {
                "news_id": v.item.news_id,
                "title": v.item.title,
                "available_at": v.item.available_at.isoformat(),
                "stance": v.stance,
                "note": v.note,
            }
            for v in news_views
        ],
    }


def run_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    db_path: str = "data/research_ledger.duckdb",
    data_root: str = "data",
    news_source: str | None = None,
) -> None:
    storage = StorageLayer(data_root=data_root)
    ledger = AdviceLedger(db_path=Path(db_path))

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                raw = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/api/advice":
                qs = parse_qs(parsed.query)
                symbol = qs.get("symbol", ["ETHUSDT"])[0]
                as_of_str = qs.get("as_of", ["2026-12-06T09:00:00Z"])[0].replace("Z", "+00:00")
                as_of = datetime.fromisoformat(as_of_str)
                equity = float(qs.get("equity", ["10000"])[0])
                dd_budget = float(qs.get("dd_budget", ["0.02"])[0])
                self._send_json(
                    200,
                    build_payload(storage, symbol, as_of, equity, dd_budget, news_source=news_source),
                )
                return

            if parsed.path == "/api/ledger":
                with ledger._connect() as conn:
                    rows = conn.execute(
                        """
                        SELECT advice_id, symbol, horizon, side, leverage, status, net_pnl, attribution
                        FROM advice_ledger ORDER BY created_at DESC LIMIT 50
                        """
                    ).fetchall()
                cols = ["advice_id", "symbol", "horizon", "side", "leverage", "status", "net_pnl", "attribution"]
                self._send_json(200, [dict(zip(cols, r)) for r in rows])
                return

            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            parsed = urlparse(self.path)

            if parsed.path == "/api/ledger/record":
                c = body["card"]
                card = AdviceCard(
                    symbol=c["symbol"],
                    horizon=c["horizon"],
                    side=c["side"],
                    as_of=datetime.fromisoformat(c["as_of"].replace("Z", "+00:00")),
                    entry_low=float(c["entry_low"]),
                    entry_high=float(c["entry_high"]),
                    target_low=float(c["target_low"]),
                    target_high=float(c["target_high"]),
                    stop_loss=float(c["stop_loss"]),
                    confidence=float(c.get("confidence", 0.5)),
                    reasons=list(c.get("reasons", [])),
                    model_version=str(c.get("model_version", "v1.1b-ui")),
                )
                aid = ledger.record_advice(card=card, leverage=float(c.get("leverage", 1.0)))
                self._send_json(200, {"advice_id": aid})
                return

            if parsed.path == "/api/simulate":
                plan = compute_recommended_leverage(
                    entry_price=float(body["entry_price"]),
                    stop_loss_price=float(body["stop_loss_price"]),
                    horizon=str(body["horizon"]),
                    account_equity=float(body.get("account_equity", 10000.0)),
                    max_drawdown_pct=float(body.get("max_drawdown_pct", 0.02)),
                )
                self._send_json(200, plan.__dict__)
                return

            self._send_json(404, {"error": "not found"})

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer((host, port), Handler)
    print(f"TradingBox V1.1 UI running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="TradingBox V1.1-B 本地看板服务端")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db-path", default="data/research_ledger.duckdb", help="账本DuckDB路径")
    parser.add_argument("--data-root", default="data", help="Clean层数据根目录，默认 data/")
    parser.add_argument("--news-source", default=None, help="本地资讯文件/DuckDB路径，默认回退示例资讯")
    cli_args = parser.parse_args()

    run_server(
        host=cli_args.host,
        port=cli_args.port,
        db_path=cli_args.db_path,
        data_root=cli_args.data_root,
        news_source=cli_args.news_source,
    )