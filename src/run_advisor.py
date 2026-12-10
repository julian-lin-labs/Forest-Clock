"""
Forest Clock V1.1-A 命令行入口：生成结构化建议卡 → 记入本地账本 → 到期自动对账 → 账本查询。

用法示例：
    # 生成双周期建议卡并记账（可指定历史 --as-of 做回溯）
    python -m run_advisor advise --symbol BTCUSDT --data-root data/ingest \
        --as-of 2026-12-04T12:00:00Z --format text

    # 用晚于建议时点的真实历史价格做自动对账
    python -m run_advisor settle --advice-id adv_xxxxxxxxxxxx --symbol ETHUSDT \
        --data-root data/ingest --settle-at 2026-12-06T06:40:00Z

    # 查看账本记录
    python -m run_advisor ledger --status settled --limit 20
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from research.costs import CostAssumptions
from research.data_access import load_funding_payments_for_backtest, load_ohlcv_bars_for_backtest
from research.ledger import AdviceLedger
from research.risk_budget import compute_recommended_leverage
from research.value_signals import AdviceCard, build_long_term_value_advice, build_short_medium_advice
from storage.layered_storage import StorageLayer

logger = logging.getLogger(__name__)

SUPPORTED_SYMBOLS = ("BTCUSDT", "ETHUSDT")
DEFAULT_NOTIONAL = 1000.0
DEFAULT_LEDGER_PATH = "data/research_ledger.duckdb"


def _parse_iso_utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_card_dict(card: AdviceCard, leverage: float, est_cost_rate: float, advice_id: str) -> dict[str, Any]:
    return {
        "advice_id": advice_id,
        "symbol": card.symbol,
        "horizon": card.horizon,
        "side": card.side,
        "as_of": card.as_of.isoformat(),
        "entry_range": [card.entry_low, card.entry_high],
        "target_range": [card.target_low, card.target_high],
        "stop_loss": card.stop_loss,
        "recommended_leverage": leverage,
        "estimated_round_trip_cost_rate": est_cost_rate,
        "confidence": card.confidence,
        "model_version": card.model_version,
        "reasons": list(card.reasons),
    }


def _print_advice_card_text(item: dict[str, Any]) -> None:
    e_low, e_high = item["entry_range"]
    t_low, t_high = item["target_range"]
    print(f"  symbol={item['symbol']}  horizon={item['horizon']}  side={item['side']}")
    print(f"  入场区间: [{e_low:.6f}, {e_high:.6f}]")
    print(f"  目标区间: [{t_low:.6f}, {t_high:.6f}]")
    print(f"  止损价: {item['stop_loss']:.6f}")
    print(
        f"  建议杠杆: {item['recommended_leverage']:.1f}x  "
        f"预估往返成本率: {item['estimated_round_trip_cost_rate']:.4%}  "
        f"置信度: {item['confidence']}"
    )
    print(f"  模型版本: {item['model_version']}")
    for r in item["reasons"]:
        print(f"    - {r}")
    print(f"  已记账，advice_id={item['advice_id']}")


def cmd_advise(args: argparse.Namespace) -> int:
    """为指定 symbol 生成双周期建议卡（长线价值 + 短中线趋势），并写入账本。"""
    as_of = _parse_iso_utc(args.as_of) if args.as_of else datetime.now(timezone.utc)
    cost_cfg = CostAssumptions()

    storage = StorageLayer(data_root=args.data_root)
    ledger = AdviceLedger(db_path=args.ledger_path)

    bars = load_ohlcv_bars_for_backtest(storage, args.symbol, as_of)
    if len(bars) < 2:
        print(
            f"错误：{args.symbol} 在截止时间 {as_of.isoformat()} 之前没有足够的 Clean 层数据。",
            file=sys.stderr,
        )
        return 1

    funding = load_funding_payments_for_backtest(storage, args.symbol, as_of)
    closes = [b.close for b in bars]
    funding_rates = [f.funding_rate for f in funding] if funding else []
    latest_funding_rate = funding_rates[-1] if funding_rates else 0.0

    long_card = build_long_term_value_advice(
        symbol=args.symbol,
        closes=closes,
        funding_rates=funding_rates,
        as_of=as_of,
    )
    long_plan = compute_recommended_leverage(
        entry_price=long_card.entry_high,
        stop_loss_price=long_card.stop_loss,
        horizon="long_term",
        max_drawdown_pct=args.max_drawdown_pct,
        cost_config=cost_cfg,
        holding_hours=args.holding_hours,
        funding_rate_per_8h=latest_funding_rate,
    )
    long_aid = ledger.record_advice(
        card=long_card,
        leverage=long_plan.recommended_leverage,
        notional=args.notional,
    )

    sm_card = build_short_medium_advice(
        symbol=args.symbol,
        closes=closes,
        latest_funding_rate=latest_funding_rate,
        as_of=as_of,
    )
    sm_plan = compute_recommended_leverage(
        entry_price=sm_card.entry_high,
        stop_loss_price=sm_card.stop_loss,
        horizon="short_medium",
        max_drawdown_pct=args.max_drawdown_pct,
        max_leverage_cap=args.max_leverage_cap,
        cost_config=cost_cfg,
        holding_hours=args.holding_hours,
        funding_rate_per_8h=latest_funding_rate,
    )
    sm_aid = ledger.record_advice(
        card=sm_card,
        leverage=sm_plan.recommended_leverage,
        notional=args.notional,
    )

    payload = {
        "symbol": args.symbol,
        "as_of": as_of.isoformat(),
        "notional": args.notional,
        "cards": [
            _format_card_dict(long_card, long_plan.recommended_leverage, long_plan.estimated_cost_rate, long_aid),
            _format_card_dict(sm_card, sm_plan.recommended_leverage, sm_plan.estimated_cost_rate, sm_aid),
        ],
    }

    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"=== {args.symbol} 建议卡（as_of={as_of.isoformat()}） ===\n")
        print("【长线价值建议】")
        _print_advice_card_text(payload["cards"][0])
        print()
        print("【短中线趋势建议】")
        _print_advice_card_text(payload["cards"][1])

    return 0


def cmd_settle(args: argparse.Namespace) -> int:
    """对一条已记账的建议做到期自动对账，结算价优先取晚于建议时点的真实历史数据。"""
    settle_at = _parse_iso_utc(args.settle_at)
    cost_cfg = CostAssumptions()

    storage = StorageLayer(data_root=args.data_root)
    ledger = AdviceLedger(db_path=args.ledger_path)

    source_note = "manual_exit_price"
    if args.exit_price is not None:
        exit_price = args.exit_price
        source_note = "manual_exit_price"
    else:
        if not args.symbol:
            print("错误：未指定 --exit-price 时必须指定 --symbol 以便从历史数据查找结算价。", file=sys.stderr)
            return 1
        bars = load_ohlcv_bars_for_backtest(storage, args.symbol, settle_at)
        if not bars:
            print(f"错误：{args.symbol} 在结算时间 {settle_at.isoformat()} 之前没有可用数据。", file=sys.stderr)
            return 1
        exit_price = bars[-1].close
        source_note = f"自动从历史数据取得结算价 {args.symbol}@{bars[-1].event_time.isoformat()}"

    try:
        summary = ledger.settle_advice(
            advice_id=args.advice_id,
            exit_price=exit_price,
            settled_at=settle_at,
            holding_hours=args.holding_hours,
            funding_rate_per_8h=args.funding_rate_per_8h,
            cost_config=cost_cfg,
        )
    except KeyError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    result = asdict(summary)
    result["price_source"] = source_note

    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"=== 到期对账结果：{summary.advice_id} ===")
        print(f"  symbol={summary.symbol}  side={summary.side}  来源={source_note}")
        print(f"  entry={summary.entry_price:.6f}  exit={summary.exit_price:.6f}  leverage={summary.leverage:.1f}x")
        print(f"  毛收益={summary.gross_pnl:.4f}  总成本(四项)={summary.total_cost:.4f}  净收益={summary.net_pnl:.4f}")
        print(f"  触及目标={summary.hit_target}  触及止损={summary.hit_stop}")
        print(f"  归因: {summary.attribution}")
        print(f"  说明: {summary.notes}")

    return 0


def cmd_ledger(args: argparse.Namespace) -> int:
    """查询本地账本记录，便于快速核对持仓与已结算归因。"""
    ledger = AdviceLedger(db_path=args.ledger_path)
    sql = (
        "SELECT advice_id, symbol, horizon, side, leverage, status, "
        "entry_low, entry_high, exit_price, gross_pnl, total_cost, net_pnl, attribution "
        "FROM advice_ledger "
    )
    params: list[Any] = []
    if args.status:
        sql += "WHERE status = ? "
        params.append(args.status)
    sql += "ORDER BY created_at DESC LIMIT ?"
    params.append(args.limit)

    with ledger._connect() as conn:
        rows = conn.execute(sql, params).fetchall()

    cols = [
        "advice_id", "symbol", "horizon", "side", "leverage", "status",
        "entry_low", "entry_high", "exit_price", "gross_pnl", "total_cost", "net_pnl", "attribution",
    ]
    records = [dict(zip(cols, r)) for r in rows]

    if args.format == "json":
        print(json.dumps(records, ensure_ascii=False, indent=2))
    else:
        if not records:
            print("账本中暂无匹配记录。")
            return 0
        for rec in records:
            net_str = "未结算" if rec["net_pnl"] is None else f"{rec['net_pnl']:.4f}"
            attr_str = rec["attribution"] or "-"
            print(
                f"[{rec['status']}] {rec['advice_id']} | {rec['symbol']} {rec['horizon']} "
                f"{rec['side']} {rec['leverage']:.1f}x | 净盈亏={net_str} | 归因={attr_str}"
            )
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    """汇总账本绩效复盘（原则 6 闭环）：胜率、净盈亏、成本、按品种/方向/归因拆解。"""
    ledger = AdviceLedger(db_path=args.ledger_path)
    r = ledger.performance_review()

    if args.format == "json":
        print(json.dumps({
            "total": r.total, "settled": r.settled, "open": r.open, "wins": r.wins,
            "win_rate": r.win_rate, "total_net_pnl": r.total_net_pnl,
            "total_gross_pnl": r.total_gross_pnl, "total_cost": r.total_cost,
            "avg_net_pnl": r.avg_net_pnl, "profit_factor": r.profit_factor,
            "by_attribution": r.by_attribution, "by_symbol": r.by_symbol, "by_side": r.by_side,
        }, ensure_ascii=False, indent=2))
        return 0

    if r.total == 0:
        print("账本中暂无建议记录，无法复盘。")
        return 0
    print(f"=== 绩效复盘（共 {r.total} 条：已结算 {r.settled}，未结算 {r.open}）===")
    if r.settled:
        wr = f"{r.win_rate:.1%}" if r.win_rate is not None else "—"
        pf = f"{r.profit_factor:.2f}" if r.profit_factor is not None else "—（无亏损）"
        avg = f"{r.avg_net_pnl:+.4f}" if r.avg_net_pnl is not None else "—"
        print(f"  胜率={wr}  盈亏比(z)={pf}  平均单笔净盈亏={avg}")
        print(f"  毛收益合计={r.total_gross_pnl:+.4f}  成本合计={r.total_cost:.4f}  净收益合计={r.total_net_pnl:+.4f}")
        print("  按归因：" + "  ".join(f"{k}={v}" for k, v in sorted(r.by_attribution.items())))
        print("  按品种：" + "  ".join(
            f"{k}({v['wins']}/{v['n']}, 净{v['net_pnl']:+.2f})" for k, v in r.by_symbol.items()))
        print("  按方向：" + "  ".join(
            f"{k}({v['wins']}/{v['n']}, 净{v['net_pnl']:+.2f})" for k, v in r.by_side.items()))
    else:
        print("  暂无已结算建议（先用 settle 结算后再复盘）。")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    parser = argparse.ArgumentParser(description="Forest Clock V1.1-A 结构化建议卡 CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    advise_parser = subparsers.add_parser("advise", help="生成双周期建议卡并记账")
    advise_parser.add_argument("--symbol", required=True, choices=SUPPORTED_SYMBOLS)
    advise_parser.add_argument("--data-root", default="data", help="Clean层数据根目录，默认 data/")
    advise_parser.add_argument("--ledger-path", default=DEFAULT_LEDGER_PATH, help="账本DuckDB路径")
    advise_parser.add_argument("--as-of", default=None, help="建议时点（ISO格式，默认当前时间；传历史时间可做回溯演示）")
    advise_parser.add_argument("--notional", type=float, default=DEFAULT_NOTIONAL, help="名义金额，默认1000")
    advise_parser.add_argument("--holding-hours", type=float, default=24.0, help="预估持仓小时数，默认24")
    advise_parser.add_argument("--max-drawdown-pct", type=float, default=0.02, help="单笔最大允许回撤比例，默认0.02")
    advise_parser.add_argument("--max-leverage-cap", type=float, default=3.0, help="短中线杠杆上限，默认3.0x")
    advise_parser.add_argument("--format", choices=("text", "json"), default="text")
    advise_parser.set_defaults(func=cmd_advise)

    settle_parser = subparsers.add_parser("settle", help="对一条已记账建议做到期自动对账")
    settle_parser.add_argument("--advice-id", required=True)
    settle_parser.add_argument("--data-root", default="data", help="Clean层数据根目录，默认 data/")
    settle_parser.add_argument("--ledger-path", default=DEFAULT_LEDGER_PATH, help="账本DuckDB路径")
    settle_parser.add_argument("--settle-at", required=True, help="结算时点（ISO格式），建议晚于建议时点")
    settle_parser.add_argument(
        "--symbol",
        default=None,
        choices=SUPPORTED_SYMBOLS,
        help="从历史数据自动取结算价时需要指定（与--exit-price二选一）",
    )
    settle_parser.add_argument("--exit-price", type=float, default=None, help="手动指定结算价（与--symbol二选一）")
    settle_parser.add_argument("--holding-hours", type=float, default=24.0, help="持仓小时数，用于资金费估算，默认24")
    settle_parser.add_argument("--funding-rate-per-8h", type=float, default=0.0, help="每8小时资金费率估计值，默认0")
    settle_parser.add_argument("--format", choices=("text", "json"), default="text")
    settle_parser.set_defaults(func=cmd_settle)

    ledger_parser = subparsers.add_parser("ledger", help="查看本地账本记录与归因状态")
    ledger_parser.add_argument("--ledger-path", default=DEFAULT_LEDGER_PATH, help="账本DuckDB路径")
    ledger_parser.add_argument("--status", choices=("open", "settled"), default=None)
    ledger_parser.add_argument("--limit", type=int, default=20)
    ledger_parser.add_argument("--format", choices=("text", "json"), default="text")
    ledger_parser.set_defaults(func=cmd_ledger)

    review_parser = subparsers.add_parser("review", help="绩效复盘：胜率/净盈亏/成本/归因拆解")
    review_parser.add_argument("--ledger-path", default=DEFAULT_LEDGER_PATH, help="账本DuckDB路径")
    review_parser.add_argument("--format", choices=("text", "json"), default="text")
    review_parser.set_defaults(func=cmd_review)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())