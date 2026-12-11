"""衍生品（资金费率）采集单元测试：解析、域名、区间分页去重（原则 1/3 数据可信）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ingest.derivatives import (
    FUTURES_BASE_URLS,
    DerivativesIngestor,
    parse_funding_rate_row,
)
from common.schema import DerivativeMetricType


def _row(symbol="BTCUSDT", funding_ms=1700000000000, rate="0.0001"):
    return {"symbol": symbol, "fundingTime": funding_ms, "fundingRate": rate, "markPrice": "50000.0"}


def test_parse_funding_rate_row_fields():
    received = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
    ingested = datetime(2026, 12, 10, 0, 1, tzinfo=timezone.utc)
    rec = parse_funding_rate_row(_row(rate="-0.00001234"), received, ingested)
    assert rec.symbol == "BTCUSDT"
    assert rec.metric_type == DerivativeMetricType.FUNDING_RATE
    assert rec.value == -0.00001234
    # PIT：available_at 不早于 received_at
    assert rec.available_at >= received


def test_derivatives_uses_futures_base_url():
    ing = DerivativesIngestor()
    # 未传 client 时应走 fapi 域名，而不是现货的 data-api.binance.vision
    assert ing._client._base_urls == FUTURES_BASE_URLS


class _FakeClient:
    """模拟 fapi 分页返回：给出固定的每 8h 一条序列，按 endTime 截断。"""

    def __init__(self, base_ms, count, step_ms=28_800_000):
        self.rows = [
            {"symbol": "BTCUSDT", "fundingTime": base_ms + i * step_ms, "fundingRate": "0.0001"}
            for i in range(count)
        ]
        self._base_urls = FUTURES_BASE_URLS

    def get(self, path, params):
        end_ms = params.get("endTime")
        start_ms = params.get("startTime")
        out = self.rows
        if end_ms is not None:
            out = [r for r in out if r["fundingTime"] <= end_ms]
        if start_ms is not None:
            out = [r for r in out if r["fundingTime"] >= start_ms]
        limit = params.get("limit", 1000)
        return out[-limit:]


def test_fetch_funding_rate_range_pages_and_dedups():
    base = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    fake = _FakeClient(base, count=60)  # 60 条，每 8h
    ing = DerivativesIngestor(client=fake)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = datetime(2026, 1, 21, tzinfo=timezone.utc)
    recs = ing.fetch_funding_rate_range("BTCUSDT", start, end)
    # 结果按时间升序、无重复
    times = [r.event_time for r in recs]
    assert times == sorted(times)
    assert len(times) == len(set(times))
    # 全部落在区间内
    assert all(start <= t <= end for t in times)
    assert len(recs) > 0
