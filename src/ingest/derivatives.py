"""
衍生品基础数据采集器：资金费率历史与未平仓量（OI）。

对应基线 Phase 1 交付物 5："基础衍生品数据"。
同样走公开接口，不使用任何 API Key，字段映射到 crypto_derivatives 表
（见 docs/data_dictionary.md §2.2）。

注：资金费率与未平仓量接口属于 Binance USDT 本位合约（Futures）公开数据，
与现货 K 线使用不同的 base path，但同样无需 API Key、同样走公开行情域名。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from common.schema import AssetClass, CryptoDerivative, DerivativeMetricType, QualityFlag, utcnow
from ingest.binance_client import BinancePublicClient

FUNDING_RATE_PATH = "/fapi/v1/fundingRate"
OPEN_INTEREST_HIST_PATH = "/futures/data/openInterestHist"
SOURCE_NAME = "binance_public"
# 合约接口在 fapi.binance.com（现货域名 data-api.binance.vision 上 /fapi/* 返回 404）。
# 实测本机 fapi.binance.com 可直连（2026-12-10）。
FUTURES_BASE_URLS = ("https://fapi.binance.com",)

MAX_LIMIT_PER_REQUEST = 1000


def _ms_to_utc_datetime(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def parse_funding_rate_row(
    raw_row: dict,
    received_at: datetime,
    ingested_at: datetime,
) -> CryptoDerivative:
    """解析资金费率接口单条记录。

    Binance fundingRate 原始响应示例字段：
        {"symbol": "BTCUSDT", "fundingTime": 1700000000000, "fundingRate": "0.0001"}
    """
    event_time = _ms_to_utc_datetime(int(raw_row["fundingTime"]))
    available_at = max(event_time, received_at)

    return CryptoDerivative(
        event_time=event_time,
        exchange_time=event_time,
        received_at=received_at,
        available_at=available_at,
        ingested_at=ingested_at,
        asset_class=AssetClass.CRYPTO,
        symbol=raw_row["symbol"],
        source=SOURCE_NAME,
        metric_type=DerivativeMetricType.FUNDING_RATE,
        value=float(raw_row["fundingRate"]),
        quality_flag=QualityFlag.OK,
    )


def parse_open_interest_row(
    raw_row: dict,
    symbol: str,
    received_at: datetime,
    ingested_at: datetime,
) -> CryptoDerivative:
    """解析未平仓量（OI）历史接口单条记录。

    Binance openInterestHist 原始响应示例字段：
        {"timestamp": 1700000000000, "sumOpenInterest": "12345.6", ...}
    """
    event_time = _ms_to_utc_datetime(int(raw_row["timestamp"]))
    available_at = max(event_time, received_at)

    return CryptoDerivative(
        event_time=event_time,
        exchange_time=event_time,
        received_at=received_at,
        available_at=available_at,
        ingested_at=ingested_at,
        asset_class=AssetClass.CRYPTO,
        symbol=symbol,
        source=SOURCE_NAME,
        metric_type=DerivativeMetricType.OPEN_INTEREST,
        value=float(raw_row["sumOpenInterest"]),
        quality_flag=QualityFlag.OK,
    )


class DerivativesIngestor:
    """资金费率与未平仓量采集器。"""

    def __init__(self, client: BinancePublicClient | None = None):
        # 合约接口必须走 fapi.binance.com；未显式传入 client 时用 futures 域名。
        self._client = client or BinancePublicClient(base_urls=FUTURES_BASE_URLS)

    def fetch_funding_rate(
        self,
        symbol: str,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = MAX_LIMIT_PER_REQUEST,
    ) -> list[CryptoDerivative]:
        """拉取指定交易对的资金费率历史记录。"""
        params: dict = {"symbol": symbol, "limit": limit}
        if start_time is not None:
            params["startTime"] = int(start_time.timestamp() * 1000)
        if end_time is not None:
            params["endTime"] = int(end_time.timestamp() * 1000)

        received_at = utcnow()
        raw_rows = self._client.get(FUNDING_RATE_PATH, params)
        ingested_at = utcnow()

        return [
            parse_funding_rate_row(row, received_at, ingested_at) for row in raw_rows
        ]

    def fetch_funding_rate_range(
        self,
        symbol: str,
        start_time: datetime,
        end_time: datetime,
    ) -> list[CryptoDerivative]:
        """回补指定时间区间的资金费率（8h 一条）。按 endTime 向前分页，直到覆盖 start。"""
        out: list[CryptoDerivative] = []
        cursor_end = end_time
        guard = 0
        while cursor_end > start_time and guard < 5000:
            guard += 1
            batch = self.fetch_funding_rate(
                symbol, start_time=start_time, end_time=cursor_end, limit=MAX_LIMIT_PER_REQUEST
            )
            if not batch:
                break
            out = batch + out
            earliest = min(rec.event_time for rec in batch)
            if earliest <= start_time:
                break
            # 下一批：以本批最早一条之前 1ms 作为新的 endTime
            cursor_end = earliest - timedelta(milliseconds=1)
        # 去重（同一 fundingTime 只留一条）+ 按时间排序
        seen: dict = {}
        for rec in out:
            if start_time <= rec.event_time <= end_time:
                seen[rec.event_time] = rec
        return [seen[k] for k in sorted(seen)]

    def fetch_open_interest_hist(
        self,
        symbol: str,
        period: str = "5m",
        limit: int = 500,
    ) -> list[CryptoDerivative]:
        """拉取指定交易对的未平仓量历史记录。

        注：openInterestHist 接口只能查询最近 30 天数据（Binance 官方限制），
        这是公开接口本身的限制，不是本系统施加的约束。更早期的 OI 历史数据
        目前没有官方批量回补渠道，Phase 1 阶段先只采集可获取的近期数据，
        更完整的历史回补方案记录到 docs/backlog.md。
        """
        params: dict = {"symbol": symbol, "period": period, "limit": limit}

        received_at = utcnow()
        raw_rows = self._client.get(OPEN_INTEREST_HIST_PATH, params)
        ingested_at = utcnow()

        return [
            parse_open_interest_row(row, symbol, received_at, ingested_at)
            for row in raw_rows
        ]
