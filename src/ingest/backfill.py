"""
历史回补模块：优先使用 Binance 官方公开批量历史数据（Data Vision）补齐历史，
再用 REST 接口补最近的缺口。

对应基线 Phase 1 交付物 2：
    "历史回补：优先使用币安官方公开批量历史数据补齐历史，再用接口补最近的缺口；
     支持指定时间范围补数。"

Binance Data Vision（https://data.binance.vision）提供按日/按月打包的 CSV 归档文件，
下载这些归档比逐分钟调用 REST 接口快得多、也更省请求配额，是官方推荐的历史回补方式。
"""

from __future__ import annotations

import csv
import io
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone

from common.schema import AssetClass, CryptoOhlcv1m, QualityFlag, utcnow

DATA_VISION_BASE_URL = "https://data.binance.vision"
SOURCE_NAME = "binance_public"
USER_AGENT = "tradingbox-ingest/0.0 (public-data-only; no-api-key)"

# Binance Data Vision 现货日线 K 线归档路径模板（UTC 日期）：
#   /data/spot/daily/klines/{symbol}/{interval}/{symbol}-{interval}-{date}.zip
DAILY_KLINE_PATH_TEMPLATE = (
    "/data/spot/daily/klines/{symbol}/1m/{symbol}-1m-{date}.zip"
)

# CSV 列顺序与 REST klines 接口的原始行格式完全一致（见 ingest/klines.py 的文档字符串）。
CSV_COLUMN_COUNT = 12


class BackfillDownloadError(RuntimeError):
    """下载或解析某一天的历史归档文件失败时抛出。"""


def _daily_archive_url(symbol: str, date: datetime) -> str:
    date_str = date.strftime("%Y-%m-%d")
    path = DAILY_KLINE_PATH_TEMPLATE.format(symbol=symbol, date=date_str)
    return f"{DATA_VISION_BASE_URL}{path}"


def _download_daily_archive(symbol: str, date: datetime) -> bytes:
    url = _daily_archive_url(symbol, date)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        raise BackfillDownloadError(
            f"下载历史归档失败：{url}（HTTP {exc.code}）。"
            "若该日期尚无归档（如当日数据尚未打包），应改用 REST 接口补数。"
        ) from exc
    except urllib.error.URLError as exc:
        raise BackfillDownloadError(f"网络错误：{url}（{exc.reason}）") from exc


def _parse_daily_archive(
    zip_bytes: bytes, symbol: str, ingested_at: datetime
) -> list[CryptoOhlcv1m]:
    """解析一个每日归档 zip 文件，转换为标准 CryptoOhlcv1m 记录列表。

    归档本身的"下载时间"不是 received_at 的合理定义——这批数据理论上在
    当天收盘时刻就已经公开存在，available_at 仍按 event_time 计算
    （与 docs/time_spec.md §2.1 的历史回补规则一致），但 quality_flag
    标记为 BACKFILLED，供下游识别这批数据来自批量回补而非实时轮询。
    """
    records: list[CryptoOhlcv1m] = []
    received_at = utcnow()  # 本次回补操作实际发生的时间，仅用于审计追溯

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        csv_names = [n for n in zf.namelist() if n.endswith(".csv")]
        if not csv_names:
            raise BackfillDownloadError("归档中未找到 CSV 文件")

        with zf.open(csv_names[0]) as csv_file:
            text_stream = io.TextIOWrapper(csv_file, encoding="utf-8")
            reader = csv.reader(text_stream)
            for row in reader:
                if len(row) < CSV_COLUMN_COUNT - 3:
                    continue  # 跳过空行/格式异常行
                try:
                    open_time_ms = int(row[0])
                    open_price, high, low, close, volume = (
                        float(row[1]),
                        float(row[2]),
                        float(row[3]),
                        float(row[4]),
                        float(row[5]),
                    )
                    close_time_ms = int(row[6])
                    quote_volume = float(row[7])
                    trade_count = int(row[8])
                except (ValueError, IndexError):
                    continue  # 跳过表头或格式异常行，不中断整批处理

                event_time = datetime.fromtimestamp(
                    close_time_ms / 1000, tz=timezone.utc
                )
                records.append(
                    CryptoOhlcv1m(
                        event_time=event_time,
                        exchange_time=event_time,
                        received_at=received_at,
                        available_at=event_time,  # 历史回补：用 event_time，见模块文档
                        ingested_at=ingested_at,
                        asset_class=AssetClass.CRYPTO,
                        symbol=symbol,
                        source=SOURCE_NAME,
                        open=open_price,
                        high=high,
                        low=low,
                        close=close,
                        volume=volume,
                        quote_volume=quote_volume,
                        trade_count=trade_count,
                        quality_flag=QualityFlag.BACKFILLED,
                    )
                )
    return records


class HistoricalBackfiller:
    """BTC/ETH 1 分钟 K 线历史回补器（基于 Binance Data Vision 每日归档）。"""

    def fetch_daily_archive(self, symbol: str, date: datetime) -> list[CryptoOhlcv1m]:
        """下载并解析指定交易对在指定 UTC 日期的全部 1 分钟 K 线。

        Args:
            symbol: 交易对代码，如 "BTCUSDT"。
            date: 目标 UTC 日期（时间部分会被忽略，只取年月日）。

        Returns:
            该日全部 1 分钟 K 线记录列表，quality_flag 均为 BACKFILLED。

        Raises:
            BackfillDownloadError: 下载或解析失败（如该日期尚无归档文件）。
        """
        zip_bytes = _download_daily_archive(symbol, date)
        ingested_at = utcnow()
        return _parse_daily_archive(zip_bytes, symbol, ingested_at)

    def fetch_range(
        self, symbol: str, start_date: datetime, end_date: datetime
    ) -> list[CryptoOhlcv1m]:
        """回补指定日期范围内（含首尾）全部可获取的每日归档数据。

        单日下载失败不会中断整体流程，而是跳过该日并在返回值中体现
        （缺失的日期不会出现在结果里，调用方可自行对比日期范围发现缺口，
        与数据质量检查模块配合使用）。

        Args:
            symbol: 交易对代码。
            start_date: 起始 UTC 日期（含）。
            end_date: 结束 UTC 日期（含）。

        Returns:
            按 event_time 升序排列的记录列表。
        """
        all_records: list[CryptoOhlcv1m] = []
        current = start_date
        while current.date() <= end_date.date():
            try:
                daily_records = self.fetch_daily_archive(symbol, current)
                all_records.extend(daily_records)
            except BackfillDownloadError:
                # 该日归档不可用（可能是数据源尚未打包该日数据），跳过，
                # 由上层数据质量检查发现并报告这个缺口。
                pass
            current += timedelta(days=1)

        all_records.sort(key=lambda r: r.event_time)
        return all_records
