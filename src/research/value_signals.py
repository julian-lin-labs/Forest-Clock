from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

HorizonType = Literal["short_medium", "long_term"]
SignalSide = Literal["long", "flat"]


@dataclass(frozen=True)
class AdviceCard:
    symbol: str
    horizon: HorizonType
    side: SignalSide
    as_of: datetime
    entry_low: float
    entry_high: float
    target_low: float
    target_high: float
    stop_loss: float
    confidence: float
    reasons: list[str] = field(default_factory=list)
    model_version: str = "v1.1a-baseline-v1"


def _percentile_rank(values: list[float], current: float) -> float:
    if not values:
        return 0.5
    less_or_equal = sum(1 for v in values if v <= current)
    return less_or_equal / len(values)


def _sample_std(values: list[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    var = sum((x - mean) ** 2 for x in values) / (n - 1)
    return var ** 0.5


def build_long_term_value_advice(
    symbol: str,
    closes: list[float],
    funding_rates: list[float],
    as_of: datetime,
    lookback_bars: int = 1440,
    target_upside_pct: float = 0.25,
    stop_loss_pct: float = 0.12,
    model_version: str = "v1.1a-value-v1",
) -> AdviceCard:
    """基于历史价格分位、中长线波动率与资金费率均值的价值型建议。"""
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    if not closes:
        raise ValueError("closes must not be empty")

    window = closes[-lookback_bars:] if len(closes) > lookback_bars else list(closes)
    spot = float(window[-1])
    pct_rank = _percentile_rank(window, spot)

    returns = [
        (window[i] - window[i - 1]) / window[i - 1]
        for i in range(1, len(window))
        if window[i - 1] > 0
    ]
    vol = _sample_std(returns)
    avg_funding = (sum(funding_rates) / len(funding_rates)) if funding_rates else 0.0

    reasons: list[str] = [
        f"历史收盘价分位={pct_rank:.2f}（窗口={len(window)}根）",
        f"区间单步波动率={vol:.4%}",
        f"均值资金费率={avg_funding:.6f}",
    ]

    # 价格处于低分位且资金费率未明显过热，给出中长线偏多建议；否则观望
    if pct_rank <= 0.35 and avg_funding <= 0.0005:
        side: SignalSide = "long"
        entry_low = round(spot * (1.0 - max(0.01, vol * 2.0)), 6)
        entry_high = round(spot, 6)
        target_low = round(spot * (1.0 + target_upside_pct * 0.75), 6)
        target_high = round(spot * (1.0 + target_upside_pct * 1.25), 6)
        stop_loss = round(spot * (1.0 - stop_loss_pct), 6)
        confidence = round(min(0.9, max(0.3, (0.4 - pct_rank) * 1.5 + 0.35)), 4)
        reasons.append("处于历史低分位区间且资金费率温和，具备中长线配置窗口")
    else:
        side = "flat"
        entry_low = round(spot, 6)
        entry_high = round(spot, 6)
        target_low = round(spot, 6)
        target_high = round(spot, 6)
        stop_loss = round(spot * (1.0 - stop_loss_pct), 6)
        confidence = round(min(0.85, max(0.2, pct_rank)), 4)
        reasons.append("未同时满足低分位与温和资金费率条件，保持观望")

    return AdviceCard(
        symbol=symbol,
        horizon="long_term",
        side=side,
        as_of=as_of,
        entry_low=entry_low,
        entry_high=entry_high,
        target_low=target_low,
        target_high=target_high,
        stop_loss=stop_loss,
        confidence=confidence,
        reasons=reasons,
        model_version=model_version,
    )


def build_short_medium_advice(
    symbol: str,
    closes: list[float],
    latest_funding_rate: float,
    as_of: datetime,
    fast_window: int = 20,
    slow_window: int = 60,
    momentum_window: int = 30,
    target_pct: float = 0.04,
    stop_loss_pct: float = 0.02,
    model_version: str = "v1.1a-sm-v1",
) -> AdviceCard:
    """结合均线趋势、动量符号与最新资金费率生成短中期建议。"""
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    if not closes:
        raise ValueError("closes must not be empty")

    spot = float(closes[-1])
    fast_sma = (
        sum(closes[-fast_window:]) / min(len(closes), fast_window)
    )
    slow_sma = (
        sum(closes[-slow_window:]) / min(len(closes), slow_window)
    )
    mom_base = (
        closes[-1 - momentum_window]
        if len(closes) > momentum_window
        else closes[0]
    )
    momentum_ret = (spot - mom_base) / mom_base if mom_base > 0 else 0.0

    reasons: list[str] = [
        f"快线SMA({fast_window})={fast_sma:.4f} vs 慢线SMA({slow_window})={slow_sma:.4f}",
        f"{momentum_window}周期动量={momentum_ret:.4%}",
        f"当前资金费率={latest_funding_rate:.6f}",
    ]

    if fast_sma > slow_sma and momentum_ret > 0 and latest_funding_rate <= 0.001:
        side: SignalSide = "long"
        entry_low = round(min(spot, fast_sma), 6)
        entry_high = round(spot, 6)
        target_low = round(spot * (1.0 + target_pct * 0.7), 6)
        target_high = round(spot * (1.0 + target_pct * 1.3), 6)
        stop_loss = round(spot * (1.0 - stop_loss_pct), 6)
        confidence = round(min(0.88, max(0.35, 0.5 + momentum_ret * 5.0)), 4)
        reasons.append("均线多头排列且动量为正，资金费率未明显过热")
    else:
        side = "flat"
        entry_low = round(spot, 6)
        entry_high = round(spot, 6)
        target_low = round(spot, 6)
        target_high = round(spot, 6)
        stop_loss = round(spot * (1.0 - stop_loss_pct), 6)
        confidence = 0.25
        reasons.append("趋势或资金费率条件未对齐，建议空仓观望")

    return AdviceCard(
        symbol=symbol,
        horizon="short_medium",
        side=side,
        as_of=as_of,
        entry_low=entry_low,
        entry_high=entry_high,
        target_low=target_low,
        target_high=target_high,
        stop_loss=stop_loss,
        confidence=confidence,
        reasons=reasons,
        model_version=model_version,
    )