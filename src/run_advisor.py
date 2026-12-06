"""
TradingBox V1.1-A 命令行入口：生成结构化建议卡 → 记入本地账本 → 到期自动对账。

用法示例：
    # 为 BTCUSDT 生成双周期建议并记账（使用当前时间作为建议时点）
    python -m run_advisor advise --symbol BTCUSDT --data-root data

    # 用历史某个时间点作为建议时点生成建议并记账（回溯演示，不用"现在"）
    python -m run_advisor advise --symbol BTCUSDT --data-root data \\
        --as-of 2026-12-03T00:00:00

    # 对一条已记账的建议做到期结算（用真实的、晚于建议时点的历史价格结算）
    python -m run_advisor settle --advice-id adv_xxxxxxxxxxxx --data-root data \\
        --settle-at 2026-12-04T00:00:00

这是 V1.1 需求文档 §2.2/§3.3 要求的"CLI 版结构化建议卡输出"交付物，
对应 V1.1-A 验收标准里"能对历史和最新数据生成完整建议、自动完成到期
盈亏与四项成本归因对账"的要求。

不涉及任何自动下单——只生成建议文本和账本记录，执行仍需人工决策
（V1.1 文档 §1：定位为"本地优先的量化与价值决策副驾驶"）。
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone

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
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _print_advice_card(card: AdviceCard, leverage: float, advice_id: str) -> None:
    print(f"  symbol={card.symbol}  horizon={card.horizon}  side={card.side}")
    print(f"  入场区间: [{card.entry_low:.6f}, {card.entry_high:.6f}]")
    print(f"  目标区间: [{card.target_low:.6f}, {card.target_high:.6f}]")
    print(f"  止损价: {card.stop_loss:.6f}")
    print(f"  建议杠杆: {leverage:.1f}x  置信度: {card.confidence}")
    print(f"  模型版本: {card.model_version}")
    for r in card.reasons:
        print(f"    - {r}")
    print(f"  已记账，advice_id={advice_id}")


def cmd_advise(args: argparse.Namespace) -> int:
    """为指定 symbol 生成双周期建议卡（长线价值 + 短中线趋势），并写入账本。"""
    as_of = _parse_iso_utc(args.as_of) if args.as_of else datetime.now(timezone.utc)

    storage = StorageLayer(data_root=args.data_root)
    ledger = AdviceLedger(db_path=args.ledger_path)

    bars = load_ohlcv_bars_for_backtest(storage, args.symbol, as_of)
    if len(bars) < 2:
        print(f"错误：{args.symbol} 在截止时间 {as_of.isoformat()} 之前没有足够的 Clean 层数据。", file=sys.stderr)
        return 1

    funding = load_funding_payments_for_backtest(storage, args.symbol, as_of)
    closes = [b.close for b in bars]
    funding_rates = [f.funding_rate for f in funding] if funding else []
    latest_funding_rate = funding_rates[-1] if funding_rates else 0.0

    print(f"=== {args.symbol} 建议卡（as_of={as_of.isoformat()}） ===\n")

    long_card = build_long_term_value_advice(
        symbol=args.symbol, closes=closes, funding_rates=funding_rates, as_of=as_of,
    )
    long_plan = compute_recommended_leverage(
        entry_price=long_card.entry_high, stop_loss_price=long_card.stop_loss,
        horizon="long_term", max_drawdown_pct=args.max_drawdown_pct,
    )
    long_aid = ledger.record_advice(card=long_card, leverage=long_plan.recommended_leverage, notional=args.notional)
    print("【长线价值建议】")
    _print_advice_card(long_card, long_plan.recommended_leverage, long_aid)
    print()

    sm_card = build_short_medium_advice(
        symbol=args.symbol, closes=closes, latest_funding_rate=latest_funding_rate, as_of=as_of,
    )
    sm_plan = compute_recommended_leverage(
        entry_price=sm_card.entry_high, stop_loss_price=sm_card.stop_loss,
        horizon="short_medium", max_drawdown_pct=args.max_drawdown_pct, max_leverage_cap=args.max_leverage_cap,
    )
    sm_aid = ledger.record_advice(card=sm_card, leverage=sm_plan.recommended_leverage, notional=args.notional)
    print("【短中线趋势建议】")
    _print_advice_card(sm_card, sm_plan.recommended_leverage, sm_aid)

    return 0


def cmd_settle(args: argparse.Namespace) -> int:
    """对一条已记账的建议做到期自动对账，结算价来自真实历史数据（而不是建议时点的现价）。"""
    settle_at = _parse_iso_utc(args.settle_at)

    storage = StorageLayer(data_root=args.data_root)
    ledger = AdviceLedger(db_path=args.ledger_path)

    if args.exit_price is not None:
        exit_price = args.exit_price
    else:
        if not args.symbol:
            print("错误：未指定 --exit-price 时必须指定 --symbol 以便从历史数据查找结算价。", file=sys.stderr)
            return 1
        bars = load_ohlcv_bars_for_backtest(storage, args.symbol, settle_at)
        if not bars:
            print(f"错误：{args.symbol} 在结算时间 {settle_at.isoformat()} 之前没有可用数据。", file=sys.stderr)
            return 1
        exit_price = bars[-1].close
        print(f"（自动从历史数据取得结算价：{args.symbol} 在 {bars[-1].event_time.isoformat()} 的收盘价 {exit_price:.6f}）")

    try:
        summary = ledger.settle_advice(
            advice_id=args.advice_id, exit_price=exit_price, settled_at=settle_at,
            holding_hours=args.holding_hours, funding_rate_per_8h=args.funding_rate_per_8h,
        )
    except KeyError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    print(f"=== 到期对账结果：{summary.advice_id} ===")
    print(f"  symbol={summary.symbol}  side={summary.side}")
    print(f"  entry={summary.entry_price:.6f}  exit={summary.exit_price:.6f}  leverage={summary.leverage:.1f}x")
    print(f"  毛收益={summary.gross_pnl:.4f}  总成本(四项)={summary.total_cost:.4f}  净收益={summary.net_pnl:.4f}")
    print(f"  触及目标={summary.hit_target}  触及止损={summary.hit_stop}")
    print(f"  归因: {summary.attribution}")
    print(f"  说明: {summary.notes}")

    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    parser = argparse.ArgumentParser(description="TradingBox V1.1-A 结构化建议卡 CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    advise_parser = subparsers.add_parser("advise", help="生成双周期建议卡并记账")
    advise_parser.add_argument("--symbol", required=True, choices=SUPPORTED_SYMBOLS)
    advise_parser.add_argument("--data-root", default="data", help="Clean层数据根目录，默认 data/")
    advise_parser.add_argument("--ledger-path", default=DEFAULT_LEDGER_PATH, help="账本DuckDB路径")
    advise_parser.add_argument("--as-of", default=None, help="建议时点（ISO格式，默认当前时间；传历史时间可做回溯演示）")
    advise_parser.add_argument("--notional", type=float, default=DEFAULT_NOTIONAL, help="名义金额，默认1000")
    advise_parser.add_argument("--max-drawdown-pct", type=float, default=0.02, help="单笔最大允许回撤比例，默认0.02")
    advise_parser.add_argument("--max-leverage-cap", type=float, default=3.0, help="短中线杠杆上限，默认3.0x")
    advise_parser.set_defaults(func=cmd_advise)

    settle_parser = subparsers.add_parser("settle", help="对一条已记账建议做到期自动对账")
    settle_parser.add_argument("--advice-id", required=True)
    settle_parser.add_argument("--data-root", default="data", help="Clean层数据根目录，默认 data/")
    settle_parser.add_argument("--ledger-path", default=DEFAULT_LEDGER_PATH, help="账本DuckDB路径")
    settle_parser.add_argument("--settle-at", required=True, help="结算时点（ISO格式），必须晚于建议时点才有意义")
    settle_parser.add_argument("--symbol", default=None, choices=SUPPORTED_SYMBOLS,
                                help="从历史数据自动取结算价时需要指定（与--exit-price二选一）")
    settle_parser.add_argument("--exit-price", type=float, default=None, help="手动指定结算价（与--symbol二选一）")
    settle_parser.add_argument("--holding-hours", type=float, default=24.0, help="持仓小时数，用于资金费估算，默认24")
    settle_parser.add_argument("--funding-rate-per-8h", type=float, default=0.0, help="每8小时资金费率估计值，默认0")
    settle_parser.set_defaults(func=cmd_settle)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
