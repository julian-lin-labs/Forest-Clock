"""
BTC/ETH 1 分钟 K 线采集器。

对应基线 Phase 1 交付物 1：
- 范围：Binance 现货 BTCUSDT、ETHUSDT 的 1 分钟 K 线（更高周期由此聚合生成，不另行抓取）。
- 保存原始响应与时间字段：exchange_time、received_at、ingested_at。
- 支持限频处理、断线或超时重试（由 BinancePublicClient 负责）、幂等写入
  （重复运行不产生重复数据——由上层存储模块的 upsert 逻辑保证，本模块
  只负责把同一根 K 线的多次采集结果转换成完全相同的记录，使去重可行）。

available_at 的计算规则见 docs/time_spec.md §2.1：
    available_at = max(event_time, received_at)
"""

from __future__ import annotations

from datetime import datetime, timezone

from common.schema import AssetClass, CryptoOhlcv1m, QualityFlag, utcnow
from ingest.binance_client import BinancePublicClient

KLINES_PATH = "/api/v3/klines"
SOURCE_NAME = "binance_public"

# Binance kline interval 字符串；Phase 1 范围只采集 1m，更高周期由 Clean 层聚合。
INTERVAL_1M = "1m"

MAX_LIMIT_PER_REQUEST = 1000  # Binance klines 接口单次请求最大条数


def _ms_to_utc_datetime(ms: int) -> datetime:
    """把 Binance 返回的毫秒级时间戳转换为带 UTC 时区的 datetime。"""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def parse_kline_row(
    raw_row: list,
    symbol: str,
    received_at: datetime,
    ingested_at: datetime,
) -> CryptoOhlcv1m:
    """把 Binance klines 接口返回的单行原始数据解析为 CryptoOhlcv1m 记录。

    Binance klines 原始行格式（固定 12 个字段的列表）：
        [
            0 开盘时间(ms), 1 开盘价, 2 最高价, 3 最低价, 4 收盘价, 5 成交量,
            6 收盘时间(ms), 7 成交额, 8 成交笔数,
            9 主动买入成交量, 10 主动买入成交额, 11 忽略字段
        ]

    本系统取"收盘时间"作为 event_time（K 线所代表的那一分钟结束的时刻），
    与 docs/time_spec.md §2.1 的定义一致。

    Args:
        raw_row: Binance klines 接口返回的单行原始列表。
        symbol: 标准化后的交易对代码，如 "BTCUSDT"。
        received_at: 本地采集进程实际收到该响应的时间（带 UTC 时区）。
        ingested_at: 本次写入存储层的时间（带 UTC 时区）。

    Returns:
        解析后的 CryptoOhlcv1m 记录，quality_flag 默认为 OK
        （真正的质量检查在 src/quality/ 模块中进行，此处只做字段映射）。
    """
    if len(raw_row) < 9:
        raise ValueError(f"K 线原始数据字段数不足，期望至少 9 个字段，实际：{raw_row}")

    open_time_ms, open_price, high, low, close, volume = raw_row[0:6]
    close_time_ms, quote_volume, trade_count = raw_row[6:9]

    event_time = _ms_to_utc_datetime(int(close_time_ms))
    exchange_time = event_time  # Binance 未单独提供"交易所标记时间"，用收盘时间代替

    available_at = max(event_time, received_at)

    return CryptoOhlcv1m(
        event_time=event_time,
        exchange_time=exchange_time,
        received_at=received_at,
        available_at=available_at,
        ingested_at=ingested_at,
        asset_class=AssetClass.CRYPTO,
        symbol=symbol,
        source=SOURCE_NAME,
        open=float(open_price),
        high=float(high),
        low=float(low),
        close=float(close),
        volume=float(volume),
        quote_volume=float(quote_volume),
        trade_count=int(trade_count),
        quality_flag=QualityFlag.OK,
    )


class KlineIngestor:
    """BTC/ETH 1 分钟 K 线采集器。

    只负责"从 Binance 公开接口拉取并解析成标准记录"，不负责写存储——
    存储层的幂等 upsert 逻辑在 src/storage/ 模块中实现，保持单一职责、
    低耦合（符合基线"模块化与低耦合"工作规则）。
    """

    def __init__(self, client: BinancePublicClient | None = None):
        self._client = client or BinancePublicClient()

    def fetch_klines(
        self,
        symbol: str,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = MAX_LIMIT_PER_REQUEST,
    ) -> list[CryptoOhlcv1m]:
        """拉取指定交易对在给定时间范围内的 1 分钟 K 线（单次请求，最多 limit 条）。

        Args:
            symbol: 交易对代码，如 "BTCUSDT"、"ETHUSDT"。
            start_time: 起始时间（含），带 UTC 时区；为 None 时由接口返回最新数据。
            end_time: 结束时间（含），带 UTC 时区。
            limit: 单次请求最大条数，不超过 MAX_LIMIT_PER_REQUEST。

        Returns:
            解析后的 CryptoOhlcv1m 记录列表，按 event_time 升序排列
            （与 Binance 接口返回顺序一致）。
        """
        if limit > MAX_LIMIT_PER_REQUEST:
            raise ValueError(
                f"单次请求条数不能超过 {MAX_LIMIT_PER_REQUEST}，传入：{limit}"
            )

        params: dict = {"symbol": symbol, "interval": INTERVAL_1M, "limit": limit}
        if start_time is not None:
            params["startTime"] = int(start_time.timestamp() * 1000)
        if end_time is not None:
            params["endTime"] = int(end_time.timestamp() * 1000)

        received_at = utcnow()
        raw_rows = self._client.get(KLINES_PATH, params)
        ingested_at = utcnow()

        return [
            parse_kline_row(row, symbol, received_at, ingested_at) for row in raw_rows
        ]

    def fetch_klines_range(
        self,
        symbol: str,
        start_time: datetime,
        end_time: datetime,
    ) -> list[CryptoOhlcv1m]:
        """拉取指定交易对在 [start_time, end_time] 范围内的全部 1 分钟 K 线。

        自动分页：每次请求最多 MAX_LIMIT_PER_REQUEST 条，用上一页最后一条
        K 线的 event_time + 1 分钟作为下一页的 startTime，直到覆盖整个区间。
        这是基线要求的"支持指定时间范围补数"的核心实现。

        Args:
            symbol: 交易对代码。
            start_time: 区间起始时间（含），带 UTC 时区。
            end_time: 区间结束时间（含），带 UTC 时区。

        Returns:
            按 event_time 升序排列、去除分页边界重复的完整记录列表。
        """
        from datetime import timedelta

        all_records: list[CryptoOhlcv1m] = []
        cursor = start_time
        seen_event_times: set[datetime] = set()

        while cursor <= end_time:
            batch = self.fetch_klines(
                symbol,
                start_time=cursor,
                end_time=end_time,
                limit=MAX_LIMIT_PER_REQUEST,
            )
            if not batch:
                break

            for record in batch:
                if record.event_time not in seen_event_times:
                    all_records.append(record)
                    seen_event_times.add(record.event_time)

            last_event_time = batch[-1].event_time
            next_cursor = last_event_time + timedelta(minutes=1)
            if next_cursor <= cursor:
                # 防御性保护：避免因接口返回异常导致游标不前进而死循环
                break
            cursor = next_cursor

            if len(batch) < MAX_LIMIT_PER_REQUEST:
                # 本页数据量不足一整页，说明已经到达区间末尾
                break

        all_records.sort(key=lambda r: r.event_time)
        return all_records
