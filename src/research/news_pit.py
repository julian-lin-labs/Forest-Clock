from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

AlignmentStance = Literal["aligned", "divergent", "neutral"]


@dataclass(frozen=True)
class NewsItem:
    news_id: str
    symbol: str
    title: str
    published_at: datetime
    available_at: datetime
    sentiment: float  # [-1.0, 1.0]
    source: str = "local_feed"
    summary: str = ""


@dataclass(frozen=True)
class AlignedNewsView:
    item: NewsItem
    stance: AlignmentStance
    note: str


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def filter_news_as_of(
    items: list[NewsItem],
    as_of: datetime,
    symbol: str | None = None,
) -> list[NewsItem]:
    """严格 PIT 过滤：仅保留 available_at <= as_of 且已发布的资讯。"""
    cutoff = ensure_utc(as_of)
    sym = symbol.upper() if symbol else None
    result: list[NewsItem] = []

    for item in items:
        pub = ensure_utc(item.published_at)
        avail = ensure_utc(item.available_at)
        if avail < pub:
            raise ValueError(f"Invalid PIT timestamps on {item.news_id}: available_at < published_at")
        if avail > cutoff:
            continue
        if sym and item.symbol.upper() not in {sym, "ALL", "MARKET"}:
            continue
        result.append(item)

    result.sort(key=lambda x: (ensure_utc(x.available_at), x.news_id))
    return result


def evaluate_news_alignment(
    items: list[NewsItem],
    signal_side: Literal["long", "flat", "short"],
    as_of: datetime,
    symbol: str | None = None,
) -> list[AlignedNewsView]:
    """先做严格 PIT 截断，再评估资讯情绪与当前建议方向的共振/背离。"""
    pit_items = filter_news_as_of(items=items, as_of=as_of, symbol=symbol)
    views: list[AlignedNewsView] = []

    for item in pit_items:
        if signal_side == "flat":
            stance: AlignmentStance = "neutral"
            note = "当前建议观望，资讯仅作背景观察"
        elif signal_side == "long":
            if item.sentiment >= 0.25:
                stance = "aligned"
                note = "偏多情绪与看多建议共振"
            elif item.sentiment <= -0.25:
                stance = "divergent"
                note = "偏空资讯与看多建议背离，注意波动与成本"
            else:
                stance = "neutral"
                note = "中性资讯，不改变原有模型信号"
        else:
            if item.sentiment <= -0.25:
                stance = "aligned"
                note = "偏空情绪与看空/风控建议共振"
            elif item.sentiment >= 0.25:
                stance = "divergent"
                note = "偏多资讯与看空建议背离，警惕反弹风险"
            else:
                stance = "neutral"
                note = "中性资讯，不改变原有模型信号"

        views.append(AlignedNewsView(item=item, stance=stance, note=note))

    return views