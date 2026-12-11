"""统一实验入口（阶段 3 子项 1）：一条命令生成可复现实验报告。

用法（仓库根目录）：
    .venv/bin/python scripts/run_experiment.py --data-root <数据根目录> \
        [--symbols BTCUSDT,ETHUSDT] [--strategies buy_and_hold,sma_crossover,momentum_reversal] \
        [--start 2026-12-04T00:00:00Z] [--as-of-end 2026-12-11T00:00:00Z] \
        [--window-hours 24] [--out-dir experiments]

一次运行对每个 品种×策略 同时给出三口径：全区间回测（含四项成本+资金费）、
滚动子区间验证+统计检验、跨 regime 环境分段，并记录数据哈希、配置快照与
Git commit，产出一份 JSON（机读、全字段）+ 一份 Markdown（人读）报告。
核心逻辑在 src/research/experiment_report.py（纯函数，可单测）；本脚本只是
加载层（PIT 读取）与落盘。

确定性：相同数据/配置重复运行，报告数值字段一致；JSON 里仅 generated_at
（生成时刻）会变，不参与结论。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from research.costs import load_cost_assumptions
from research.data_access import load_funding_payments_for_backtest, load_ohlcv_bars_for_backtest
from research.experiment_record import get_current_git_commit
from research.experiment_report import (
    build_experiment_markdown,
    build_experiment_report,
    chart_filename,
    render_strategy_chart,
)
from storage.layered_storage import StorageLayer


def _parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def main() -> int:
    parser = argparse.ArgumentParser(description="统一实验报告（阶段 3）")
    parser.add_argument("--data-root", required=True, help="分层数据根目录（含 clean/crypto_ohlcv_1m 等）")
    parser.add_argument("--symbols", default="BTCUSDT,ETHUSDT", help="逗号分隔的交易对")
    parser.add_argument("--strategies", default="buy_and_hold,sma_crossover,momentum_reversal",
                        help="逗号分隔的基线名")
    parser.add_argument("--start", default=None, help="起始时刻 ISO（UTC），早于此时刻的 K 线/资金费不进入报告")
    parser.add_argument("--as-of-end", default=None, help="PIT 截止时刻 ISO（UTC），默认当前时间")
    parser.add_argument("--window-hours", type=float, default=24, help="滚动验证子区间长度（小时）")
    parser.add_argument("--out-dir", default="experiments", help="报告输出目录")
    args = parser.parse_args()

    as_of_end = _parse_iso(args.as_of_end) if args.as_of_end else datetime.now(timezone.utc)
    start = _parse_iso(args.start) if args.start else None
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    strategies = [s.strip() for s in args.strategies.split(",") if s.strip()]

    storage = StorageLayer(data_root=args.data_root)
    symbol_data = {}
    for symbol in symbols:
        bars = load_ohlcv_bars_for_backtest(storage, symbol, as_of_end)
        funding = load_funding_payments_for_backtest(storage, symbol, as_of_end)
        if start is not None:
            bars = [b for b in bars if b.event_time >= start]
            funding = [f for f in funding if f.event_time >= start]
        if not bars:
            print(f"[{symbol}] 无可用 Clean 数据（--start={start}），终止：请核对 --data-root/--start。")
            return 2
        symbol_data[symbol] = (bars, funding)
        print(f"[{symbol}] {len(bars)} 根 K 线，{len(funding)} 条资金费")

    report = build_experiment_report(
        symbol_data=symbol_data,
        strategies=strategies,
        assumptions=load_cost_assumptions(),
        window=timedelta(hours=args.window_hours),
        git_commit=get_current_git_commit(),
        generated_at=datetime.now(timezone.utc).isoformat(),
    )

    os.makedirs(args.out_dir, exist_ok=True)
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    stem = os.path.join(args.out_dir, f"{date_str}_stage3_experiment_{report['combined_data_hash'][:8]}")
    with open(stem + ".json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    with open(stem + ".md", "w", encoding="utf-8") as f:
        f.write(build_experiment_markdown(report))

    for symbol in sorted(report["symbols"]):
        for name in sorted(report["symbols"][symbol]["strategies"]):
            s = report["symbols"][symbol]["strategies"][name]
            chart_path = os.path.join(args.out_dir, chart_filename(report, symbol, name))
            os.makedirs(os.path.dirname(chart_path), exist_ok=True)
            with open(chart_path, "w", encoding="utf-8") as f:
                f.write(render_strategy_chart(symbol, name, s["full"]["equity_curve"],
                                                s["regime"]["per_regime"]))

    print(f"报告 JSON：{stem}.json")
    print(f"报告 MD ：{stem}.md")
    for symbol in sorted(report["symbols"]):
        for name in sorted(report["symbols"][symbol]["strategies"]):
            s = report["symbols"][symbol]["strategies"][name]
            print(f"  [{symbol}/{name}] 全区间净收益={s['full']['total_net_pnl']:.4f} "
                  f"成交{s['full']['trades']}次 滚动合计={s['rolling']['total_net_pnl']:.4f} "
                  f"提示{len(s['overfit_hints'])}条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
