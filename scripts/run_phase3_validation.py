"""
Phase 3 真实数据验收脚本：对 BTCUSDT / ETHUSDT 各运行一次三个基线的滚动验证，
用真实 Clean 层数据，生成正式的 experiments/ 滚动验证记录文件。

用法（在仓库根目录下）：
    python -m scripts.run_phase3_validation --data-root <真实数据根目录>

一次性验收驱动脚本，不是 src/research/ 核心模块的一部分，调用已验收通过的
research.validation / research.stats / research.experiment_record。
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "src")

from research.baselines import buy_and_hold_signal, momentum_signal, sma_crossover_signal
from research.costs import load_cost_assumptions
from research.data_access import load_funding_payments_for_backtest, load_ohlcv_bars_for_backtest
from research.experiment_record import ExperimentContext, get_current_git_commit, write_validation_experiment_record
from research.validation import compare_across_symbols, run_rolling_validation
from storage.layered_storage import StorageLayer

BASELINES = {
    "buy_and_hold": buy_and_hold_signal,
    "sma_crossover": sma_crossover_signal,
    "momentum_reversal": momentum_signal,
}

SYMBOLS = ["BTCUSDT", "ETHUSDT"]
ROLLING_WINDOW = timedelta(hours=24)


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 3 滚动验证真实数据验收运行")
    parser.add_argument("--data-root", default="data", help="数据根目录")
    parser.add_argument("--as-of-end", default=None, help="回测截止时间（ISO格式UTC，默认当前时间）")
    args = parser.parse_args()

    as_of_end = (
        datetime.fromisoformat(args.as_of_end).replace(tzinfo=timezone.utc)
        if args.as_of_end
        else datetime.now(timezone.utc)
    )

    storage = StorageLayer(data_root=args.data_root)
    assumptions = load_cost_assumptions()
    git_commit = get_current_git_commit()
    window_description = f"固定{ROLLING_WINDOW} 窗口滚动切分，不重叠、不随机、覆盖全部可用数据区间"

    print("=== Phase 3 滚动验证真实数据验收运行 ===")
    print(f"data_root={args.data_root}  as_of_end={as_of_end.isoformat()}  git_commit={git_commit}")
    print(f"rolling_window={ROLLING_WINDOW}  成本假设={assumptions}")
    print()

    results_by_baseline: dict[str, dict[str, object]] = {name: {} for name in BASELINES}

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
            result = run_rolling_validation(
                symbol=symbol, baseline_name=baseline_name, bars=bars,
                funding_payments=funding, signal_fn=signal_fn,
                assumptions=assumptions, window=ROLLING_WINDOW,
            )
            elapsed = time.time() - t1
            results_by_baseline[baseline_name][symbol] = result

            print(
                f"  [{symbol}/{baseline_name}] 子区间{len(result.subinterval_results)}个  "
                f"总成交{result.total_trades}次  总净收益={result.total_net_pnl:.4f}  "
                f"胜率检验z={result.win_rate_test.z_score}  "
                f"收益t值={result.return_t_test.t_statistic}  "
                f"一致性占比={result.consistency.positive_ratio}  "
                f"耗时={elapsed:.2f}s"
            )

            funding_note = "" if funding else "该品种资金费率记录为空（已知缺口：衍生品接口本机不可达），净收益中资金费率项恒为0。"
            context = ExperimentContext(
                experiment_id=f"EXP-PHASE3-{symbol}-{baseline_name}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}",
                executed_by="AWS Quick (via Hermes 执行)", experiment_type="滚动验证回测",
                phase="Phase 3", data_symbol=symbol,
                data_time_range=f"{data_start} ~ {data_end}（共{len(bars)}根K线）",
                config_path="configs/cost_defaults.yaml", git_commit=git_commit,
            )
            file_path = write_validation_experiment_record(
                context, result,
                goal=f"对 {baseline_name} 基线在 {symbol} 真实 Clean 层数据上做固定窗口滚动验证，"
                     f"检验其表现在不同子区间上是否稳定，以及是否具有统计显著性。",
                window_description=window_description,
                execution_notes=f"数据加载耗时 {load_elapsed:.2f}s，滚动验证执行耗时 {elapsed:.2f}s。",
                issues=funding_note or "无",
                conclusion=(
                    f"{baseline_name} 在 {symbol} 上共 {len(result.subinterval_results)} 个子区间，"
                    f"总净收益={result.total_net_pnl:.4f}。{result.consistency.note}"
                ),
                short_topic=f"phase3_{symbol.lower()}_{baseline_name}",
            )
            print(f"    -> {file_path}")
        print()

    print("=== 跨品种对比 ===")
    for baseline_name, by_symbol in results_by_baseline.items():
        if len(by_symbol) < 2:
            continue
        comparison = compare_across_symbols(baseline_name, by_symbol)
        ranked = comparison.ranked_by_total_net_pnl()
        print(f"[{baseline_name}] 按总净收益排名: {ranked}")


if __name__ == "__main__":
    main()
