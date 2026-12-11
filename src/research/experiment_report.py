"""统一实验报告（阶段 3 子项 1）：一条命令生成可复现实验报告的核心逻辑。

背景：此前全区间回测（scripts/run_phase2_baselines.py）、滚动验证
（scripts/run_phase3_validation.py）、跨环境验证（scripts/run_regime_validation.py）
是三个独立脚本、三种输出形态，且记录里没有数据哈希、没有多重比较校正。
本模块把三口径收进同一份结构化报告，并补上可复现三要素：

- 数据哈希：对实际加载的 K 线 + 资金费逐行规范化后做 SHA256，报告里记录，
  换数据必然换哈希；
- 配置快照：成本假设、regime 判定参数、滚动窗口、策略集全部进报告，
  并算配置哈希（成本/窗口/策略集变了哈希就变）；
- Git commit：由调用方传入（CLI 用 experiment_record.get_current_git_commit）。

多重比较：一次运行同时比较 m = 品种数 × 策略数 组结果，若直接拿 5% 显著性
逐个宣称"有效"，假阳性会被放大。本模块按 Bonferroni 给出校正后 α，
原始显著但校正后不显著的策略在 overfit_hints 里显式提示（不自动改结论，
只提示复核——与 regime/一致性提示同一风格：朴素、透明、不冒充严格统计证明）。

确定性：相同输入（数据、配置、策略集）两次构建，报告内容逐字节相同
（generated_at 由调用方传入，测试传固定值；CLI 传当前时间，它是时间戳，
不参与策略结论字段）。
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from statistics import NormalDist

from research.backtest import run_signal_backtest
from research.baselines import buy_and_hold_signal, momentum_signal, sma_crossover_signal
from research.costs import CostAssumptions
from research.data_access import FundingPayment, OhlcvBar
from research.regime import REGIMES, RegimeConfig, run_regime_validation
from research.stats import binomial_win_rate_test
from research.validation import run_rolling_validation

BASELINE_FNS = {
    "buy_and_hold": buy_and_hold_signal,
    "sma_crossover": sma_crossover_signal,
    "momentum_reversal": momentum_signal,
}

ALPHA = 0.05  # 与 research.stats 的 5% 显著性口径一致

# 成交样本低于此数时，胜率/均值检验基本没有分辨力，只做提示不做结论。
MIN_RELIABLE_TRADES = 30


def compute_data_hash(symbol: str, bars: list[OhlcvBar], funding: list[FundingPayment]) -> str:
    """对实际加载的数据做规范化 SHA256（顺序固定：按输入顺序，加载层已按时间升序）。

    字段用 repr(float) 序列化，保证同一数据在不同运行间逐字节可复现；
    任一根 K 线或一条资金费变化，哈希必然变化。
    """
    h = hashlib.sha256()
    h.update(f"symbol={symbol}\n".encode())
    for b in bars:
        h.update(
            f"{b.event_time.isoformat()}|{b.available_at.isoformat()}|"
            f"{b.open!r}|{b.high!r}|{b.low!r}|{b.close!r}|{b.volume!r}\n".encode()
        )
    h.update(b"funding:\n")
    for f in funding:
        h.update(f"{f.event_time.isoformat()}|{f.available_at.isoformat()}|{f.funding_rate!r}\n".encode())
    return h.hexdigest()


def compute_config_hash(assumptions: CostAssumptions, regime_cfg: RegimeConfig,
                          window: timedelta, strategies: list[str]) -> tuple[str, dict]:
    """配置快照哈希：成本假设 + regime 参数 + 滚动窗口 + 策略集的规范化 JSON。"""
    payload = {
        "costs": {
            "maker_fee_rate": assumptions.maker_fee_rate,
            "taker_fee_rate": assumptions.taker_fee_rate,
            "spread_bps": assumptions.spread_bps,
            "slippage_bps": assumptions.slippage_bps,
        },
        "regime": {
            "vol_window_bars": regime_cfg.vol_window_bars,
            "trend_window_bars": regime_cfg.trend_window_bars,
            "vol_high_threshold": regime_cfg.vol_high_threshold,
            "efficiency_threshold": regime_cfg.efficiency_threshold,
        },
        "rolling_window_hours": window.total_seconds() / 3600.0,
        "strategies": sorted(strategies),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(), payload


def bonferroni_alpha(n_comparisons: int, alpha: float = ALPHA) -> float:
    """Bonferroni 校正后显著性水平 α/m（m<=0 时退回原 α，不抛除零）。"""
    if n_comparisons <= 0:
        return alpha
    return alpha / n_comparisons


def binomial_significant_after_bonferroni(n_trades: int, n_wins: int,
                                          n_comparisons: int) -> bool:
    """胜率二项检验在 Bonferroni 校正后的 α 下是否仍显著（单侧 z，与 stats 同口径）。

    用标准正态分位数（statistics.NormalDist，标准库）算校正临界值：
    z > Φ⁻¹(1 - α_adj/2) 视为显著。与 research.stats 的单侧简化判断一致，
    只是把临界值从 1.96 换成校正后的临界值。
    """
    result = binomial_win_rate_test(n_trades, n_wins)
    if result.z_score is None:
        return False
    alpha_adj = bonferroni_alpha(n_comparisons)
    critical = NormalDist().inv_cdf(1 - alpha_adj / 2)
    return result.z_score > critical


def _test_to_dict(test) -> dict:
    return {
        "note": test.note,
        **{k: getattr(test, k) for k in
           ("n_trades", "n_wins", "win_rate", "z_score", "is_significant_05",
            "n_observations", "mean", "std", "t_statistic",
            "n_subintervals", "n_positive", "positive_ratio", "is_consistent")
           if hasattr(test, k)},
    }


def _strategy_section(symbol: str, name: str, signal_fn, bars, funding,
                        assumptions, regime_cfg, window, n_comparisons: int) -> dict:
    full = run_signal_backtest(
        symbol=symbol, baseline_name=name, bars=bars,
        funding_payments=funding, signal_fn=signal_fn, assumptions=assumptions,
    )
    full_wins = sum(1 for t in full.trades if t.net_pnl(assumptions) > 0)
    full_win_test = binomial_win_rate_test(full.trade_count, full_wins)

    rolling = run_rolling_validation(
        symbol=symbol, baseline_name=name, bars=bars,
        funding_payments=funding, signal_fn=signal_fn,
        assumptions=assumptions, window=window,
    )

    regime = run_regime_validation(
        symbol, name, bars, signal_fn,
        funding_payments=funding, assumptions=assumptions, cfg=regime_cfg,
    )

    hints: list[str] = []
    if not funding:
        hints.append("资金费率记录为空：净收益不含资金费项，解释净收益时须注明此缺口。")
    if full.trade_count < MIN_RELIABLE_TRADES:
        hints.append(
            f"全区间成交样本过少（n={full.trade_count} < {MIN_RELIABLE_TRADES}），"
            "胜率/均值类统计结论不可靠。"
        )
    if (full_win_test.is_significant_05
            and not binomial_significant_after_bonferroni(
                full.trade_count, full_wins, n_comparisons)):
        hints.append(
            f"多重比较提示：胜率检验原始 5% 显著，但同时比较 m={n_comparisons} 组，"
            f"Bonferroni 校正后 α={bonferroni_alpha(n_comparisons):.4f} 不再显著，"
            "单独宣称策略有效前须复核。"
        )
    if not rolling.consistency.is_consistent:
        hints.append(f"滚动一致性不足：{rolling.consistency.note}")
    if (full.total_net_pnl > 0) != (rolling.total_net_pnl > 0) and full.trade_count and rolling.total_trades:
        hints.append(
            "方向不一致提示：全区间净收益与滚动子区间合计净收益符号相反，"
            "汇总数字对子区间划分敏感，不宜直接采信单一口径。"
        )
    hints.extend(regime.notes)

    equity_curve = []
    running = 0.0
    for t in full.trades:
        running += t.net_pnl(assumptions)
        equity_curve.append({"time": t.exit_time.isoformat(), "cum_net_pnl": running})

    return {
        "full": {
            "trades": full.trade_count,
            "wins": full_wins,
            "total_gross_pnl": full.total_gross_pnl,
            "total_cost": full.total_cost,
            "total_net_pnl": full.total_net_pnl,
            "win_rate_test": _test_to_dict(full_win_test),
            "equity_curve": equity_curve,
        },
        "rolling": {
            "window_hours": window.total_seconds() / 3600.0,
            "n_subintervals": len(rolling.subinterval_results),
            "total_trades": rolling.total_trades,
            "total_net_pnl": rolling.total_net_pnl,
            "win_rate_test": _test_to_dict(rolling.win_rate_test),
            "return_t_test": _test_to_dict(rolling.return_t_test),
            "consistency": _test_to_dict(rolling.consistency),
            "subintervals": [
                {
                    "start": r.window.start.isoformat(),
                    "end": r.window.end.isoformat(),
                    "trades": r.backtest_result.trade_count,
                    "net_pnl": r.backtest_result.total_net_pnl,
                }
                for r in rolling.subinterval_results
            ],
        },
        "regime": {
            "per_regime": {
                reg: {
                    "n_bars": regime.per_regime[reg].n_bars,
                    "trades": regime.per_regime[reg].trade_count,
                    "win_rate": regime.per_regime[reg].win_rate,
                    "total_gross_pnl": regime.per_regime[reg].total_gross_pnl,
                    "total_net_pnl": regime.per_regime[reg].total_net_pnl,
                }
                for reg in REGIMES
            },
            "notes": list(regime.notes),
        },
        "overfit_hints": hints,
    }


def build_experiment_report(
    *,
    symbol_data: dict[str, tuple[list[OhlcvBar], list[FundingPayment]]],
    strategies: list[str],
    assumptions: CostAssumptions,
    regime_cfg: RegimeConfig | None = None,
    window: timedelta = timedelta(hours=24),
    git_commit: str | None = None,
    generated_at: str | None = None,
) -> dict:
    """构建统一实验报告（纯函数：相同输入必得相同输出，不做任何 IO）。

    Args:
        symbol_data: {symbol: (bars, funding)}，bars/funding 已按 PIT 加载层口径排序。
        strategies: 基线名列表（BASELINE_FNS 的键），未知策略名直接抛 ValueError。
    """
    regime_cfg = regime_cfg or RegimeConfig()
    unknown = [s for s in strategies if s not in BASELINE_FNS]
    if unknown:
        raise ValueError(f"未知策略：{unknown}，可选：{sorted(BASELINE_FNS)}")

    symbols = sorted(symbol_data)
    strategies_sorted = sorted(set(strategies))
    n_comparisons = len(symbols) * len(strategies_sorted)
    config_hash, config_payload = compute_config_hash(
        assumptions, regime_cfg, window, strategies_sorted)

    sections = {}
    for symbol in symbols:
        bars, funding = symbol_data[symbol]
        data_hash = compute_data_hash(symbol, bars, funding)
        sections[symbol] = {
            "data": {
                "n_bars": len(bars),
                "start": bars[0].event_time.isoformat() if bars else None,
                "end": bars[-1].event_time.isoformat() if bars else None,
                "n_funding": len(funding),
                "data_hash": data_hash,
            },
            "strategies": {
                name: _strategy_section(
                    symbol, name, BASELINE_FNS[name], bars, funding,
                    assumptions, regime_cfg, window, n_comparisons)
                for name in strategies_sorted
            },
        }

    combined = hashlib.sha256(
        "".join(sections[s]["data"]["data_hash"] for s in symbols).encode()
    ).hexdigest()

    return {
        "schema_version": 1,
        "generated_at": generated_at,
        "git_commit": git_commit,
        "combined_data_hash": combined,
        "config": {**config_payload, "config_hash": config_hash},
        "multiple_comparisons": {
            "m": n_comparisons,
            "alpha": ALPHA,
            "bonferroni_alpha": bonferroni_alpha(n_comparisons),
        },
        "symbols": sections,
    }


def chart_filename(report: dict, symbol: str, strategy: str) -> str:
    """单个 品种×策略 图表的相对路径（文件名带合并数据哈希，与报告一一对应）。"""
    return f"charts/stage3_{report['combined_data_hash'][:8]}_{symbol.lower()}_{strategy}.svg"


def render_strategy_chart(symbol: str, strategy: str, equity_curve: list[dict],
                            per_regime: dict) -> str:
    """纯标准库 SVG：上半累计净收益曲线（全区间按成交顺序），下半 regime 净收益柱状。

    确定性渲染（无随机、无时间戳）：相同输入必得相同字符串。无成交/全零时
    降级为带文字说明的空图，不抛异常。
    """
    from xml.sax.saxutils import escape

    W, H = 720, 460
    curve_x0, curve_x1, curve_y0, curve_y1 = 60, 700, 46, 210
    bar_x0, bar_y0, bar_y1 = 60, 300, 420
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" role="img">',
        f"<title>{escape(symbol)} / {escape(strategy)} 累计净收益与 regime 对比</title>",
        f'<rect x="0" y="0" width="{W}" height="{H}" fill="#ffffff"/>',
        f'<text x="{curve_x0}" y="22" font-size="15" font-family="sans-serif">'
        f"{escape(symbol)} / {escape(strategy)} 累计净收益（按成交顺序）</text>",
    ]

    values = [float(p["cum_net_pnl"]) for p in equity_curve]
    if values:
        lo, hi = min(0.0, min(values)), max(0.0, max(values))
        if hi == lo:
            hi = lo + 1.0
        pad = (hi - lo) * 0.05
        lo -= pad
        hi += pad

        def y_of(v: float) -> float:
            return curve_y1 - (v - lo) / (hi - lo) * (curve_y1 - curve_y0)

        zero_y = y_of(0.0)
        parts.append(
            f'<line x1="{curve_x0}" y1="{zero_y:.1f}" x2="{curve_x1}" y2="{zero_y:.1f}" '
            f'stroke="#999999" stroke-dasharray="4 3"/>')
        if len(values) == 1:
            parts.append(
                f'<circle cx="380" cy="{y_of(values[0]):.1f}" r="3" fill="#1565c0"/>')
        else:
            pts = " ".join(
                f"{curve_x0 + i * (curve_x1 - curve_x0) / (len(values) - 1):.1f},{y_of(v):.1f}"
                for i, v in enumerate(values))
            parts.append(
                f'<polyline points="{pts}" fill="none" stroke="#1565c0" stroke-width="1.6"/>')
        parts.append(
            f'<text x="{curve_x0}" y="{curve_y1 + 16}" font-size="11" font-family="sans-serif">'
            f"末值 {values[-1]:.2f}（{len(values)} 笔）</text>")
    else:
        parts.append(
            f'<text x="{curve_x0}" y="130" font-size="13" font-family="sans-serif">无成交，曲线为空</text>')

    parts.append(
        f'<text x="{bar_x0}" y="262" font-size="15" font-family="sans-serif">'
        "各 regime 净收益（全区间口径分组对比，非连续净值）</text>")
    reg_values = [float(per_regime[r]["total_net_pnl"]) for r in REGIMES]
    max_abs = max((abs(v) for v in reg_values), default=0.0) or 1.0
    slot = (700 - bar_x0) / len(REGIMES)
    zero_bar_y = bar_y0 + 60
    parts.append(
        f'<line x1="{bar_x0}" y1="{zero_bar_y}" x2="700" y2="{zero_bar_y}" stroke="#999999"/>')
    for i, (reg, v) in enumerate(zip(REGIMES, reg_values)):
        bh = abs(v) / max_abs * 55
        x = bar_x0 + i * slot + slot * 0.2
        y = zero_bar_y - bh if v >= 0 else zero_bar_y
        color = "#2e7d32" if v >= 0 else "#c62828"
        parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{slot * 0.6:.1f}" height="{bh:.1f}" fill="{color}"/>')
        parts.append(
            f'<text x="{x + slot * 0.3:.1f}" y="{bar_y1 + 16}" font-size="11" '
            f'text-anchor="middle" font-family="sans-serif">{escape(reg)}</text>')
        parts.append(
            f'<text x="{x + slot * 0.3:.1f}" y="{(y - 4) if v >= 0 else (y + bh + 13):.1f}" '
            f'font-size="11" text-anchor="middle" font-family="sans-serif">{v:.2f}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def build_experiment_markdown(report: dict) -> str:
    """把统一报告渲染成 Markdown（确定性渲染：字段排序固定、无随机内容）。"""
    cfg = report["config"]
    mc = report["multiple_comparisons"]
    lines = [
        "# Forest Clock 统一实验报告（阶段 3）",
        "",
        f"- **生成时间（UTC）：** {report.get('generated_at') or '（未记录）'}",
        f"- **Git commit：** {report.get('git_commit') or '（未能自动获取）'}",
        f"- **数据哈希（合并）：** `{report['combined_data_hash']}`",
        f"- **配置哈希：** `{cfg['config_hash']}`",
        f"- **成本假设：** maker={cfg['costs']['maker_fee_rate']} taker={cfg['costs']['taker_fee_rate']} "
        f"spread={cfg['costs']['spread_bps']}bps slippage={cfg['costs']['slippage_bps']}bps（手续费+点差+滑点+资金费）",
        f"- **滚动窗口：** {cfg['rolling_window_hours']} 小时；**策略集：** {', '.join(cfg['strategies'])}",
        f"- **多重比较：** 共 {mc['m']} 组，原始 α={mc['alpha']}，Bonferroni 校正后 α={mc['bonferroni_alpha']:.4f}",
        "",
    ]
    for symbol in sorted(report["symbols"]):
        sec = report["symbols"][symbol]
        d = sec["data"]
        lines += [
            f"## {symbol}",
            "",
            f"- 数据：{d['n_bars']} 根 K 线（{d['start']} ~ {d['end']}），资金费 {d['n_funding']} 条",
            f"- 数据哈希：`{d['data_hash']}`",
            "",
        ]
        for name in sorted(sec["strategies"]):
            s = sec["strategies"][name]
            f, r = s["full"], s["rolling"]
            lines += [
                f"### {name}",
                "",
                f"![{symbol} {name} 累计净收益与 regime 对比]({chart_filename(report, symbol, name)})",
                "",
                f"- 全区间：成交 {f['trades']} 次，毛收益 {f['total_gross_pnl']:.4f}，"
                f"总成本 {f['total_cost']:.4f}，净收益 {f['total_net_pnl']:.4f}",
                f"- 滚动验证（{r['n_subintervals']} 个子区间）：成交 {r['total_trades']} 次，"
                f"合计净收益 {r['total_net_pnl']:.4f}；胜率检验：{r['win_rate_test']['note']}；"
                f"子区间一致性：{r['consistency']['note']}",
                "- 跨环境表现（regime）：",
            ]
            for reg in REGIMES:
                pr = s["regime"]["per_regime"][reg]
                wr = f"{pr['win_rate']:.0%}" if pr["win_rate"] is not None else "—"
                lines.append(
                    f"  - {reg}：K线 {pr['n_bars']} 根，成交 {pr['trades']} 次，胜率 {wr}，净收益 {pr['total_net_pnl']:+.4f}"
                )
            if s["overfit_hints"]:
                lines.append("- 提示：")
                lines += [f"  - {h}" for h in s["overfit_hints"]]
            lines.append("")
    return "\n".join(lines)
