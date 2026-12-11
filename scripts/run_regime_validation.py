"""跨市场环境验证真实数据运行（原则 4）。

用法：
    python -m scripts.run_regime_validation --data-root <真实数据根目录>

在每个品种上，把 K 线按行情状态（趋势/震荡 × 高/低波动）分段，
对每个基线策略分别评估，输出各环境下的成交与净收益，并给出
"是否只在单一环境盈利"的环境依赖性提示。

注意：分组后各段在时间上不连续，本脚本用于相对对比与稳定性判断，
不作为精确净值。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone

from research.baselines import buy_and_hold_signal, momentum_signal, sma_crossover_signal
from research.data_access import load_funding_payments_for_backtest, load_ohlcv_bars_for_backtest
from research.regime import REGIMES, RegimeConfig, run_regime_validation
from storage.layered_storage import StorageLayer

BASELINES = {
    "buy_and_hold": buy_and_hold_signal,
    "sma_crossover": sma_crossover_signal,
    "momentum_reversal": momentum_signal,
}
SYMBOLS = ["BTCUSDT", "ETHUSDT"]


def main() -> None:
    parser = argparse.ArgumentParser(description="跨市场环境验证（原则 4）")
    parser.add_argument("--data-root", default="data", help="数据根目录")
    parser.add_argument("--as-of-end", default=None, help="回测截止时间（ISO 格式 UTC，默认当前时间）")
    args = parser.parse_args()

    as_of_end = (
        datetime.fromisoformat(args.as_of_end).replace(tzinfo=timezone.utc)
        if args.as_of_end
        else datetime.now(timezone.utc)
    )
    cfg = RegimeConfig()
    storage = StorageLayer(data_root=args.data_root)

    print("=== 跨市场环境验证（原则 4：趋势/震荡 × 高/低波动）===")
    print(f"data_root={args.data_root}  as_of_end={as_of_end.isoformat()}")
    print(f"状态判定：vol_window={cfg.vol_window_bars} 根, trend_window={cfg.trend_window_bars} 根, "
          f"高波动阈值={cfg.vol_high_threshold}, 趋势阈值={cfg.efficiency_threshold}")
    print()

    for symbol in SYMBOLS:
        bars = load_ohlcv_bars_for_backtest(storage, symbol, as_of_end)
        funding = load_funding_payments_for_backtest(storage, symbol, as_of_end)
        print(f"===== {symbol}  K线 {len(bars)} 根，资金费 {len(funding)} 条 =====")
        for name, fn in BASELINES.items():
            r = run_regime_validation(symbol, name, bars, fn, funding_payments=funding, cfg=cfg)
            parts = []
            for reg in REGIMES:
                s = r.per_regime.get(reg)
                if s and s.n_bars:
                    wr = f"{s.win_rate:.0%}" if s.win_rate is not None else "—"
                    parts.append(f"{reg}: 成交{s.trade_count}/胜{wr}/净{s.total_net_pnl:+.1f}")
            print(f"  [{name}] " + " | ".join(parts))
            for note in r.notes:
                print(f"      → {note}")
        print()


if __name__ == "__main__":
    main()
