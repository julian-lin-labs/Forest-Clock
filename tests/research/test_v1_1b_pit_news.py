from datetime import datetime, timedelta, timezone

import pytest

from research.news_pit import NewsItem, evaluate_news_alignment, filter_news_as_of


def test_filter_news_strictly_excludes_future_available_at() -> None:
    t0 = datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)
    past = NewsItem(
        news_id="past",
        symbol="ETHUSDT",
        title="Past news",
        published_at=t0 - timedelta(hours=1),
        available_at=t0 - timedelta(minutes=30),
        sentiment=0.5,
    )
    future = NewsItem(
        news_id="future",
        symbol="ETHUSDT",
        title="Future news",
        published_at=t0 + timedelta(minutes=10),
        available_at=t0 + timedelta(minutes=15),
        sentiment=0.9,
    )
    filtered = filter_news_as_of([future, past], as_of=t0, symbol="ETHUSDT")
    assert [x.news_id for x in filtered] == ["past"]


def test_evaluate_news_alignment_and_reject_invalid_timestamps() -> None:
    t0 = datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)
    item = NewsItem(
        news_id="n1",
        symbol="BTCUSDT",
        title="Bullish note",
        published_at=t0 - timedelta(hours=2),
        available_at=t0 - timedelta(hours=1),
        sentiment=0.6,
    )
    aligned = evaluate_news_alignment([item], signal_side="long", as_of=t0, symbol="BTCUSDT")
    assert len(aligned) == 1
    assert aligned[0].stance == "aligned"

    bad = NewsItem(
        news_id="bad",
        symbol="BTCUSDT",
        title="Bad ts",
        published_at=t0,
        available_at=t0 - timedelta(minutes=1),
        sentiment=0.1,
    )
    with pytest.raises(ValueError):
        filter_news_as_of([bad], as_of=t0)