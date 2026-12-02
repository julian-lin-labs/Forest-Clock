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

本次修复（Phase 1 fix review）新增：
- 一.2：丢弃未收盘 K 线（close_time >= received_at 的行），丢弃数量写日志。
  Binance klines 接口在查询包含"当前正在形成中"的那根 K 线时，会返回一根
  还没走完时间区间的 K 线（其收盘价等字段会随时间推移继续变化），这种数据
  不应被当作"已完结"的历史数据写入 Raw/Clean 层，否则同一根 K 线在不同时刻
  采集会得到不同的数值，破坏数据的不可变性假设。
- 一.3：received_at 必须在拿到 HTTP 响应之后取，重试等待时间不得算入。
  做法：receive_at 的取值时点紧跟在 self._client.get(...) 调用返回之后，
  而 get() 内部的所有重试/退避等待都发生在这次调用返回之前，因此重试耗时
  不会被计入 received_at（received_at 反映的是"最终成功那次请求"的完成时刻，
  不是"第一次尝试发起请求"的时刻）。
- 三.1：fetch_klines_range 分页容错——每拉到一页立刻写入 Raw（通过
  page_writer 回调），中途失败时保留已拉到的数据、把失败游标写入状态文件
  并抛出 PaginationFailure 异常（包含已成功的部分数据，不整体丢弃）。
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone

from common.schema import AssetClass, CryptoOhlcv1m, QualityFlag, utcnow
from ingest.binance_client import BinancePublicClient

logger = logging.getLogger(__name__)

KLINES_PATH = "/api/v3/klines"
SOURCE_NAME = "binance_public"

# Binance kline interval 字符串；Phase 1 范围只采集 1m，更高周期由 Clean 层聚合。
INTERVAL_1M = "1m"

MAX_LIMIT_PER_REQUEST = 1000  # Binance klines 接口单次请求最大条数


class PaginationFailure(RuntimeError):
    """分页拉取中途失败时抛出，携带已成功拉取的部分数据。

    与"整体丢弃"相对：调用方可以从 partial_records 里拿到已经成功的数据
    （通常已经被 page_writer 回调写入 Raw 层了，这里再带一份是方便调用方
    在不接 page_writer 的简单场景下也能拿到部分结果），并从 failed_cursor
    知道应该从哪个时间点续传。
    """

    def __init__(
        self,
        message: str,
        partial_records: list[CryptoOhlcv1m],
        failed_cursor: datetime,
        original_error: Exception,
    ):
        super().__init__(message)
        self.partial_records = partial_records
        self.failed_cursor = failed_cursor
        self.original_error = original_error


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


def filter_unfinished_candles(
    records: list[CryptoOhlcv1m], received_at: datetime
) -> tuple[list[CryptoOhlcv1m], int]:
    """丢弃未收盘的 K 线：event_time（即 close_time）>= received_at 的记录。

    这类记录代表"查询发生时，这根 K 线所在的时间区间还没走完"，其数值会在
    之后继续变化，不是稳定的历史数据，不应进入 Raw/Clean 层。

    Args:
        records: 待过滤的记录列表。
        received_at: 本次采集收到响应的时间，带 UTC 时区。

    Returns:
        (过滤后的记录列表, 被丢弃的记录数)。
    """
    finished = []
    dropped_count = 0
    for r in records:
        if r.event_time >= received_at:
            dropped_count += 1
        else:
            finished.append(r)

    if dropped_count > 0:
        logger.info(
            "丢弃 %d 根未收盘 K 线（event_time >= received_at=%s）。",
            dropped_count,
            received_at.isoformat(),
        )
    return finished, dropped_count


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
        drop_unfinished: bool = True,
    ) -> list[CryptoOhlcv1m]:
        """拉取指定交易对在给定时间范围内的 1 分钟 K 线（单次请求，最多 limit 条）。

        Args:
            symbol: 交易对代码，如 "BTCUSDT"、"ETHUSDT"。
            start_time: 起始时间（含），带 UTC 时区；为 None 时由接口返回最新数据。
            end_time: 结束时间（含），带 UTC 时区。
            limit: 单次请求最大条数，不超过 MAX_LIMIT_PER_REQUEST。
            drop_unfinished: 是否丢弃未收盘的 K 线（默认 True）。历史回补场景
                （明确指定的历史时间范围，不可能包含"当前"）可以传 False 跳过
                这个检查以节省一次时间比较，但实时采集必须保持 True。

        Returns:
            解析后的 CryptoOhlcv1m 记录列表，按 event_time 升序排列
            （与 Binance 接口返回顺序一致），未收盘的 K 线已被丢弃。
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

        # received_at 必须在 self._client.get() 返回之后才取（一.3 的要求）：
        # get() 内部的全部重试/退避等待都发生在它返回之前，所以这里取到的
        # received_at 反映的是"最终成功那次请求完成"的时刻，不包含任何
        # 重试等待耗时。
        raw_rows = self._client.get(KLINES_PATH, params)
        received_at = utcnow()
        ingested_at = utcnow()

        records = [
            parse_kline_row(row, symbol, received_at, ingested_at) for row in raw_rows
        ]

        if drop_unfinished:
            records, _dropped = filter_unfinished_candles(records, received_at)

        return records

    def fetch_klines_range(
        self,
        symbol: str,
        start_time: datetime,
        end_time: datetime,
        page_writer=None,
        state_file: str | None = None,
    ) -> list[CryptoOhlcv1m]:
        """拉取指定交易对在 [start_time, end_time] 范围内的全部 1 分钟 K 线。

        自动分页：每次请求最多 MAX_LIMIT_PER_REQUEST 条，用上一页最后一条
        K 线的 event_time + 1 分钟作为下一页的 startTime，直到覆盖整个区间。

        三.1 分页容错：
        - 每拉到一页，若提供了 page_writer 回调，立刻调用它把这一页写入 Raw
          （不等全部分页拉完再统一写入），这样即使后面某一页失败，前面已经
          成功的页也已经落盘，不会因为中途异常而丢失。
        - 中途失败时，抛出 PaginationFailure 异常，其中携带：
            - partial_records：已经成功拉取（且已丢弃未收盘K线后）的全部记录；
            - failed_cursor：失败发生时的游标时间点（下次续传应从这里开始）；
            - original_error：原始异常，便于排查根因。
        - 若提供了 state_file，失败时会把 {"failed_cursor": ..., "reason": ...}
          写入这个 JSON 文件，供下次运行读取并从该游标续传。

        Args:
            symbol: 交易对代码。
            start_time: 区间起始时间（含），带 UTC 时区。
            end_time: 区间结束时间（含），带 UTC 时区。
            page_writer: 可选回调，签名为 page_writer(records: list[CryptoOhlcv1m])，
                每拉到一页就调用一次，用于"立刻写入 Raw"。
            state_file: 可选，失败时持久化失败游标的 JSON 文件路径。

        Returns:
            按 event_time 升序排列、去除分页边界重复的完整记录列表（全部成功时）。

        Raises:
            PaginationFailure: 某一页拉取失败（重试耗尽后），之前已成功的页
                不会丢失，随异常一起返回。
        """
        all_records: list[CryptoOhlcv1m] = []
        cursor = start_time
        seen_event_times: set[datetime] = set()

        while cursor <= end_time:
            try:
                batch = self.fetch_klines(
                    symbol,
                    start_time=cursor,
                    end_time=end_time,
                    limit=MAX_LIMIT_PER_REQUEST,
                )
            except Exception as exc:
                logger.error(
                    "分页拉取在游标 %s 处失败：%s。已保留 %d 条之前成功的记录。",
                    cursor.isoformat(),
                    exc,
                    len(all_records),
                )
                if state_file:
                    self._write_pagination_state(state_file, cursor, str(exc))
                raise PaginationFailure(
                    f"分页拉取在游标 {cursor.isoformat()} 处失败：{exc}",
                    partial_records=all_records,
                    failed_cursor=cursor,
                    original_error=exc,
                ) from exc

            if not batch:
                break

            new_records = []
            for record in batch:
                if record.event_time not in seen_event_times:
                    new_records.append(record)
                    seen_event_times.add(record.event_time)

            if page_writer and new_records:
                page_writer(new_records)

            all_records.extend(new_records)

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

    @staticmethod
    def _write_pagination_state(state_file: str, failed_cursor: datetime, reason: str) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(state_file)) or ".", exist_ok=True)
        state = {
            "failed_cursor": failed_cursor.isoformat(),
            "reason": reason,
            "recorded_at": utcnow().isoformat(),
        }
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
