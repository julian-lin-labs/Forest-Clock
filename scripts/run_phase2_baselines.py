"""
Phase 2 真实数据验收脚本：对 BTCUSDT / ETHUSDT 各运行一次三个数学基线，
用真实 Clean 层数据，生成正式的 experiments/ 记录文件。

用法（在仓库根目录下）：
    python -m scripts.run_phase2_baselines --data-root data

这不是 Phase 2 核心模块的一部分（不放进 src/research/），只是一次性的
验收驱动脚本，调用 src/research/ 下已经写好、已测试通过的模块。
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, "src")

from research.backtest import run_signal_backtest
from research.baselines import buy_and_hold_signal, momentum_signal, sma_crossover_signal
from research.costs import load_cost_assumptions
from research.data_access import load_funding_payments_for_backtest, load_ohlcv_bars_for_backtest
from research.experiment_record import ExperimentContext, get_current_git_commit, write_experiment_record
from storage.layered_storage import StorageLayer

BASELINES = {
    "buy_and_hold": buy_and_hold_signal,
    "sma_crossover": sma_crossover_signal,
    "momentum_reversal": momentum_signal,
}

SYMBOLS = ["BTCUSDT", "ETHUSDT"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 2 基线真实数据验收运行")
    parser.add_argument("--data-root", default="data", help="数据根目录")
    parser.add_argument(
        "--as-of-end",
        default=None,
        help="回测截止时间（ISO格式UTC，默认取当前时间，即读取全部已有 Clean 数据）",
    )
    args = parser.parse_args()

    as_of_end = (
        datetime.fromisoformat(args.as_of_end).replace(tzinfo=timezone.utc)
        if args.as_of_end
        else datetime.now(timezone.utc)
    )

    storage = StorageLayer(data_root=args.data_root)
    assumptions = load_cost_assumptions()
    git_commit = get_current_git_commit()

    print(f"=== Phase 2 真实数据验收运行 ===")
    print(f"data_root={args.data_root}  as_of_end={as_of_end.isoformat()}  git_commit={git_commit}")
    print(f"成本假设: {assumptions}")
    print()

    for symbol in SYMBOLS:
        t0 = time.time()
        bars = load_ohlcv_bars_for_backtest(storage, symbol, as_of_end)
        funding = load_funding_payments_for_backtest(storage, symbol, as_of_end)
        load_elapsed = time.time() - t0

        if not bars:
            print(f"[{symbol}] 没有可用的 Clean 层数据，跳过。")
            continue

        data_start = bars[0].event_time.isoformat()
        data_end = bars[-1].event_time.isoformat()
        print(
            f"[{symbol}] 数据范围 {data_start} ~ {data_end}，共 {len(bars)} 根K线，"
            f"{len(funding)} 条资金费率记录，加载耗时 {load_elapsed:.2f}s"
        )

        for baseline_name, signal_fn in BASELINES.items():
            t1 = time.time()
            result = run_signal_backtest(
                symbol=symbol,
                baseline_name=baseline_name,
                bars=bars,
                funding_payments=funding,
                signal_fn=signal_fn,
                assumptions=assumptions,
            )
            backtest_elapsed = time.time() - t1

            print(
                f"  [{symbol}/{baseline_name}] 成交{result.trade_count}次  "
                f"毛收益={result.total_gross_pnl:.4f}  总成本={result.total_cost:.4f}  "
                f"净收益={result.total_net_pnl:.4f}  回测耗时={backtest_elapsed:.2f}s"
            )

            context = ExperimentContext(
                experiment_id=f"EXP-PHASE2-{symbol}-{baseline_name}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}",
                executed_by="AWS Quick (via Hermes 执行)",
                experiment_type="回测",
                phase="Phase 2",
                data_symbol=symbol,
                data_time_range=f"{data_start} ~ {data_end}（共{len(bars)}根K线）",
                config_path="configs/cost_defaults.yaml",
                git_commit=git_commit,
            )
            file_path = write_experiment_record(
                context,
                result,
                goal=f"验证 {baseline_name} 基线在 {symbol} 真实 Clean 层数据上的表现，"
                     f"作为 Phase 2 数学基线的正式验收记录。",
                execution_notes=(
                    f"数据加载耗时 {load_elapsed:.2f}s（{len(bars)}根K线+{len(funding)}条资金费率记录），"
                    f"回测执行耗时 {backtest_elapsed:.2f}s。"
                ),
                issues="无" if funding or baseline_name != "momentum_reversal" else "该品种资金费率记录为空，净收益中资金费率项恒为0，需留意是否为数据缺口。",
                conclusion=f"{baseline_name} 在 {symbol} 上净收益={result.total_net_pnl:.4f}，"
                            f"成交{result.trade_count}次，作为 Phase 2 基线下限参考，供后续阶段策略方法对照。",
                short_topic=f"phase2_{symbol.lower()}_{baseline_name}",
            )
            print(f"    -> {file_path}")
        print()


if __name__ == "__main__":
    main()
