"""
V1.1-A 真实数据验收脚本：用真实 Clean 层数据为 BTCUSDT/ETHUSDT 生成双周期
建议卡（长线价值 + 短中线趋势），写入本地 DuckDB 账本，并对一批历史建议
做到期自动对账归因演示。

用法（在仓库根目录下）：
    python -m scripts.run_v1_1a_demo --data-root <真实数据根目录>

设计说明：
- 复用 research.data_access 的 PIT 安全读取（不自己写SQL）。
- 复用 research.costs.load_cost_assumptions 加载统一成本假设。
- 账本写到 data/research_ledger.duckdb（已被 .gitignore 排除，不提交）。
- 这是一次性验收/演示脚本，不是 src/research/ 核心模块的一部分。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "src")

from research.data_access import load_funding_payments_for_backtest, load_ohlcv_bars_for_backtest
from research.ledger import AdviceLedger
from research.risk_budget import compute_recommended_leverage
from research.value_signals import build_long_term_value_advice, build_short_medium_advice
from storage.layered_storage import StorageLayer

SYMBOLS = ["BTCUSDT", "ETHUSDT"]


def main() -> None:
    parser = argparse.ArgumentParser(description="V1.1-A 真实数据验收演示")
    parser.add_argument("--data-root", default="data", help="Clean层数据根目录")
    parser.add_argument("--ledger-path", default="data/research_ledger.duckdb", help="账本DuckDB路径")
    parser.add_argument("--as-of-end", default=None, help="建议生成的截止时间（ISO格式UTC，默认当前时间）")
    args = parser.parse_args()

    as_of_end = (
        datetime.fromisoformat(args.as_of_end).replace(tzinfo=timezone.utc)
        if args.as_of_end
        else datetime.now(timezone.utc)
    )

    storage = StorageLayer(data_root=args.data_root)
    ledger = AdviceLedger(db_path=args.ledger_path)

    print("=== V1.1-A 真实数据验收演示 ===")
    print(f"data_root={args.data_root}  ledger_path={args.ledger_path}  as_of_end={as_of_end.isoformat()}")
    print()

    recorded_advice_ids: list[tuple[str, str, object]] = []  # (symbol, horizon, card)

    for symbol in SYMBOLS:
        bars = load_ohlcv_bars_for_backtest(storage, symbol, as_of_end)
        funding = load_funding_payments_for_backtest(storage, symbol, as_of_end)

        if len(bars) < 2:
            print(f"[{symbol}] 数据不足，跳过。")
            continue

        closes = [b.close for b in bars]
        funding_rates = [f.funding_rate for f in funding] if funding else []
        latest_funding_rate = funding_rates[-1] if funding_rates else 0.0

        # --- 长线价值建议 ---
        long_card = build_long_term_value_advice(
            symbol=symbol, closes=closes, funding_rates=funding_rates, as_of=as_of_end,
        )
        long_plan = compute_recommended_leverage(
            entry_price=long_card.entry_high, stop_loss_price=long_card.stop_loss,
            horizon="long_term", max_drawdown_pct=0.02,
        )
        print(f"[{symbol}/长线] side={long_card.side} entry=[{long_card.entry_low:.2f},{long_card.entry_high:.2f}] "
              f"target=[{long_card.target_low:.2f},{long_card.target_high:.2f}] stop={long_card.stop_loss:.2f} "
              f"confidence={long_card.confidence} leverage={long_plan.recommended_leverage}x")
        for r in long_card.reasons:
            print(f"    - {r}")
        long_aid = ledger.record_advice(card=long_card, leverage=long_plan.recommended_leverage, notional=1000.0)
        print(f"    -> 已记账，advice_id={long_aid}")
        recorded_advice_ids.append((symbol, "long_term", long_aid, long_card))

        # --- 短中线趋势建议 ---
        sm_card = build_short_medium_advice(
            symbol=symbol, closes=closes, latest_funding_rate=latest_funding_rate, as_of=as_of_end,
        )
        sm_plan = compute_recommended_leverage(
            entry_price=sm_card.entry_high, stop_loss_price=sm_card.stop_loss,
            horizon="short_medium", max_drawdown_pct=0.02, max_leverage_cap=3.0,
        )
        print(f"[{symbol}/短中线] side={sm_card.side} entry=[{sm_card.entry_low:.2f},{sm_card.entry_high:.2f}] "
              f"target=[{sm_card.target_low:.2f},{sm_card.target_high:.2f}] stop={sm_card.stop_loss:.2f} "
              f"confidence={sm_card.confidence} leverage={sm_plan.recommended_leverage}x")
        for r in sm_card.reasons:
            print(f"    - {r}")
        sm_aid = ledger.record_advice(card=sm_card, leverage=sm_plan.recommended_leverage, notional=1000.0)
        print(f"    -> 已记账，advice_id={sm_aid}")
        recorded_advice_ids.append((symbol, "short_medium", sm_aid, sm_card))
        print()

    # --- 到期自动对账演示：用建议生成时刻之后的下一个可用时点模拟"到期"结算 ---
    print("=== 到期自动对账演示 ===")
    for symbol, horizon, aid, card in recorded_advice_ids:
        bars = load_ohlcv_bars_for_backtest(storage, symbol, as_of_end)
        if not bars:
            continue
        exit_price = bars[-1].close  # 用数据区间内最新收盘价模拟到期结算价
        settled_at = bars[-1].event_time

        summary = ledger.settle_advice(
            advice_id=aid, exit_price=exit_price, settled_at=settled_at, holding_hours=24.0,
        )
        print(f"[{symbol}/{horizon}] advice_id={aid}  side={summary.side}  "
              f"entry={summary.entry_price:.2f} exit={summary.exit_price:.2f}  "
              f"gross_pnl={summary.gross_pnl:.4f}  total_cost={summary.total_cost:.4f}  "
              f"net_pnl={summary.net_pnl:.4f}  归因={summary.attribution}")
        print(f"    说明：{summary.notes}")

    print()
    print(f"账本已写入：{args.ledger_path}（本地状态文件，已被.gitignore排除，不会提交）")


if __name__ == "__main__":
    main()
