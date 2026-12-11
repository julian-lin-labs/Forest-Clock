"""统一实验报告（阶段 3 子项 1）单测：数据哈希、确定性、Bonferroni、多重口径齐全。"""
from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta, timezone

from research.costs import CostAssumptions
from research.data_access import FundingPayment, OhlcvBar
from research.experiment_report import (
    binomial_significant_after_bonferroni,
    bonferroni_alpha,
    build_experiment_markdown,
    build_experiment_report,
    compute_data_hash,
    render_strategy_chart,
)
from research.regime import REGIMES, RegimeConfig

CFG = RegimeConfig(vol_window_bars=30, trend_window_bars=120)


def _bars(closes):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [
        OhlcvBar(event_time=start + timedelta(minutes=i),
                 available_at=start + timedelta(minutes=i),
                 open=c, high=c, low=c, close=c, volume=1.0)
        for i, c in enumerate(closes)
    ]


def _trending(n=400):
    return _bars([100 * (1.001 ** i) for i in range(n)])


def _report(bars, funding=(), strategies=("buy_and_hold", "sma_crossover"), **kw):
    return build_experiment_report(
        symbol_data={"BTCUSDT": (bars, list(funding))},
        strategies=list(strategies),
        assumptions=CostAssumptions(),
        regime_cfg=CFG,
        window=timedelta(hours=6),
        git_commit="deadbeef",
        generated_at="2026-12-11T00:00:00+00:00",
        **kw,
    )


def test_data_hash_deterministic_and_sensitive():
    bars = _trending(50)
    h1 = compute_data_hash("BTCUSDT", bars, [])
    h2 = compute_data_hash("BTCUSDT", _trending(50), [])
    assert h1 == h2 and len(h1) == 64
    changed = list(bars)
    changed[-1] = dataclasses.replace(changed[-1], close=changed[-1].close + 1)
    assert compute_data_hash("BTCUSDT", changed, []) != h1
    # 资金费变化也要改变哈希
    f = FundingPayment(event_time=bars[0].event_time, available_at=bars[0].event_time, funding_rate=0.0001)
    assert compute_data_hash("BTCUSDT", bars, [f]) != h1


def test_bonferroni_thresholds():
    assert bonferroni_alpha(6) == 0.05 / 6
    assert bonferroni_alpha(0) == 0.05  # m=0 不除零
    # 60/100 胜率：z=2.0，原始 5% 显著；m=20 时校正临界约 3.02，不再显著
    assert binomial_significant_after_bonferroni(100, 60, 1) is True
    assert binomial_significant_after_bonferroni(100, 60, 20) is False
    # 240/400：z=4.0，校正后仍显著
    assert binomial_significant_after_bonferroni(400, 240, 20) is True
    # 无交易不崩
    assert binomial_significant_after_bonferroni(0, 0, 6) is False


def test_report_deterministic_same_input_same_bytes():
    bars = _trending(400)
    r1 = _report(bars)
    r2 = _report(_trending(400))
    s1 = json.dumps(r1, ensure_ascii=False, sort_keys=True)
    s2 = json.dumps(r2, ensure_ascii=False, sort_keys=True)
    assert s1 == s2
    assert r1["multiple_comparisons"]["m"] == 2
    assert r1["config"]["config_hash"] and r1["git_commit"] == "deadbeef"


def test_report_has_three_calibers_and_regime_answer():
    report = _report(_trending(400))
    strat = report["symbols"]["BTCUSDT"]["strategies"]["buy_and_hold"]
    assert strat["full"]["trades"] >= 1
    assert strat["rolling"]["n_subintervals"] >= 1
    assert set(strat["regime"]["per_regime"]) == set(REGIMES)
    # 资金费为空必须被提示（净收益口径缺口不准静默）
    assert any("资金费率记录为空" in h for h in strat["overfit_hints"])
    md = build_experiment_markdown(report)
    assert "trend_high_vol" in md and "数据哈希" in md and "Buy" not in md


def test_empty_bars_report_builds_without_crash():
    report = _report([])
    sec = report["symbols"]["BTCUSDT"]
    assert sec["data"]["n_bars"] == 0
    hints = sec["strategies"]["buy_and_hold"]["overfit_hints"]
    assert any("样本过少" in h for h in hints)


def test_chart_svg_deterministic_and_empty_safe():
    report = _report(_trending(400))
    s = report["symbols"]["BTCUSDT"]["strategies"]["buy_and_hold"]
    svg1 = render_strategy_chart("BTCUSDT", "buy_and_hold", s["full"]["equity_curve"], s["regime"]["per_regime"])
    svg2 = render_strategy_chart("BTCUSDT", "buy_and_hold", s["full"]["equity_curve"], s["regime"]["per_regime"])
    assert svg1 == svg2 and "<svg" in svg1 and ("<polyline" in svg1 or "<circle" in svg1)
    assert svg1.count("<rect") >= 5  # 背景 + 4 个 regime 柱
    # 无成交降级为空图说明，不抛异常
    empty = render_strategy_chart("BTCUSDT", "buy_and_hold", [], s["regime"]["per_regime"])
    assert "无成交" in empty and "<svg" in empty
    # MD 引用了图表文件
    assert "charts/stage3_" in build_experiment_markdown(report)


def test_unknown_strategy_rejected():
    import pytest
    with pytest.raises(ValueError):
        _report(_trending(10), strategies=("no_such_strategy",))
