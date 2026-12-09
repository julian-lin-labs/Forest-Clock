"""
历史回补模块：优先使用 Binance 官方公开批量历史数据（Data Vision）补齐历史，
再用 REST 接口补最近的缺口。

对应基线 Phase 1 交付物 2：
    "历史回补：优先使用币安官方公开批量历史数据补齐历史，再用接口补最近的缺口；
     支持指定时间范围补数。"

Binance Data Vision（https://data.binance.vision）提供按日/按月打包的 CSV 归档文件，
下载这些归档比逐分钟调用 REST 接口快得多、也更省请求配额，是官方推荐的历史回补方式。

本次修复（Phase 1 fix review，一.4）新增：
- 币安现货归档自 2025-01-01 起时间戳单位变为微秒：按数值量级识别
  （大于 1e14 视为微秒），统一换算为毫秒，开盘和收盘时间都要处理。
- 格式异常的数据行不再静默丢弃：只允许跳过首行表头；其他异常行计数，
  该日只要出现异常行就整日判为失败，记录日期、原因、行数。
- 下载 .CHECKSUM 文件并校验 SHA256，不一致则该日判为失败。
- fetch_range 不再吞异常：所有失败记录为"失败日期列表"随结果返回，
  不能让某一天的异常使整个回补崩溃。
- available_at 改为 event_time + 可配置的保守延迟（默认 60 秒），而不是
  直接等于 event_time——这样即便是"当时理论上已公开"的历史数据，也留出
  一个保守的发布延迟窗口，避免把"数据存在的时刻"和"数据保证可查询到的
  时刻"完全等同（历史归档打包、CDN 分发都需要一些时间）。
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from common.schema import AssetClass, CryptoOhlcv1m, QualityFlag, utcnow

logger = logging.getLogger(__name__)

DATA_VISION_BASE_URL = "https://data.binance.vision"
SOURCE_NAME = "binance_public"
USER_AGENT = "forest-clock-ingest/0.0 (public-data-only; no-api-key)"

# Binance Data Vision 现货日线 K 线归档路径模板（UTC 日期）：
#   /data/spot/daily/klines/{symbol}/{interval}/{symbol}-{interval}-{date}.zip
DAILY_KLINE_PATH_TEMPLATE = (
    "/data/spot/daily/klines/{symbol}/1m/{symbol}-1m-{date}.zip"
)
CHECKSUM_PATH_TEMPLATE = DAILY_KLINE_PATH_TEMPLATE + ".CHECKSUM"

# CSV 列顺序与 REST klines 接口的原始行格式完全一致（见 ingest/klines.py 的文档字符串）。
CSV_COLUMN_COUNT = 12

# 时间戳数值量级判定阈值：大于此值视为微秒，否则视为毫秒。
# 2025-01-01 00:00:00 UTC 的毫秒时间戳约为 1.7355e12，微秒时间戳约为 1.7355e15；
# 取 1e14 作为分界点，远离两者，不会误判。
MICROSECOND_THRESHOLD = 1e14

# available_at = event_time + 此延迟（可配置，默认 60 秒）。
DEFAULT_AVAILABILITY_DELAY_SECONDS = 60


class BackfillDownloadError(RuntimeError):
    """下载或解析某一天的历史归档文件失败时抛出。"""


@dataclass
class DayFailure:
    """单日回补失败记录。"""

    date: datetime
    reason: str
    malformed_row_count: int = 0


@dataclass
class DailyParseResult:
    """单日 CSV 解析结果。"""

    records: list[CryptoOhlcv1m] = field(default_factory=list)
    day_failed: bool = False
    malformed_row_count: int = 0
    date: datetime | None = None
    reason: str | None = None


@dataclass
class BackfillRangeResult:
    """fetch_range 的返回结果：成功记录 + 失败日期列表，不让异常吞掉部分结果。"""

    records: list[CryptoOhlcv1m] = field(default_factory=list)
    failed_days: list[DayFailure] = field(default_factory=list)


def normalize_timestamp_to_ms(raw_timestamp: int) -> int:
    """把可能是毫秒或微秒的时间戳统一换算为毫秒。

    按数值量级判定：大于 MICROSECOND_THRESHOLD 视为微秒，除以 1000 换算为毫秒；
    否则视为已经是毫秒，原样返回。
    """
    if raw_timestamp > MICROSECOND_THRESHOLD:
        return raw_timestamp // 1000
    return raw_timestamp


def verify_sha256_checksum(content: bytes, checksum_file_text: str) -> bool:
    """校验 content 的 SHA256 是否与 .CHECKSUM 文件内容一致。

    .CHECKSUM 文件格式（标准 sha256sum 输出格式）：
        "<64位十六进制hash>  <filename>"

    Args:
        content: 待校验的原始字节内容（通常是下载到的 zip 文件内容）。
        checksum_file_text: .CHECKSUM 文件的文本内容。

    Returns:
        True 表示校验通过，False 表示不一致。
    """
    actual_hash = hashlib.sha256(content).hexdigest()
    expected_hash = checksum_file_text.strip().split()[0].lower() if checksum_file_text.strip() else ""
    return actual_hash.lower() == expected_hash


def parse_csv_row_to_record(
    row: list[str],
    symbol: str,
    received_at: datetime,
    ingested_at: datetime,
    availability_delay_seconds: int = DEFAULT_AVAILABILITY_DELAY_SECONDS,
) -> CryptoOhlcv1m:
    """把单行 CSV 数据解析为 CryptoOhlcv1m 记录，正确处理毫秒/微秒时间戳。

    Raises:
        ValueError: 行格式不符合预期（字段数不足或类型转换失败），
            调用方应据此把该行计入"格式异常行"而不是静默跳过。
    """
    if len(row) < CSV_COLUMN_COUNT - 3:
        raise ValueError(f"字段数不足：期望至少 {CSV_COLUMN_COUNT - 3} 个字段，实际 {len(row)} 个")

    open_time_raw = int(row[0])
    open_price, high, low, close, volume = (
        float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5]),
    )
    close_time_raw = int(row[6])
    quote_volume = float(row[7])
    trade_count = int(row[8])

    open_time_ms = normalize_timestamp_to_ms(open_time_raw)
    close_time_ms = normalize_timestamp_to_ms(close_time_raw)

    event_time = datetime.fromtimestamp(close_time_ms / 1000, tz=timezone.utc)
    available_at = event_time + timedelta(seconds=availability_delay_seconds)

    return CryptoOhlcv1m(
        event_time=event_time,
        exchange_time=event_time,
        received_at=received_at,
        available_at=available_at,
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


def parse_daily_csv_text(
    csv_text: str,
    symbol: str,
    received_at: datetime,
    date: datetime,
    availability_delay_seconds: int = DEFAULT_AVAILABILITY_DELAY_SECONDS,
) -> DailyParseResult:
    """解析一整天的 CSV 文本内容。

    规则（一.4）：
    - 只允许跳过首行表头（通过"是否能成功解析为数据行"来判断是否是表头：
      第一行若解析失败，视为表头，不计入异常；若非第一行解析失败，计入
      malformed_row_count）。
    - 任何异常行（非首行）出现，整天判为失败（day_failed=True），
      记录日期、失败原因、异常行数，不静默丢弃继续处理其他行。
    """
    lines = [line for line in csv_text.splitlines() if line.strip()]
    if not lines:
        return DailyParseResult(day_failed=True, date=date, reason="CSV 内容为空")

    reader = csv.reader(lines)
    ingested_at = utcnow()

    records: list[CryptoOhlcv1m] = []
    malformed_count = 0

    for row_index, row in enumerate(reader):
        try:
            record = parse_csv_row_to_record(
                row, symbol, received_at, ingested_at, availability_delay_seconds
            )
            records.append(record)
        except (ValueError, IndexError) as exc:
            if row_index == 0:
                # 首行解析失败视为表头，允许跳过，不计入异常
                continue
            malformed_count += 1
            logger.warning(
                "解析 %s 第 %d 行失败（非表头）：%s；原始行：%r",
                symbol, row_index, exc, row,
            )

    if malformed_count > 0:
        return DailyParseResult(
            records=records,
            day_failed=True,
            malformed_row_count=malformed_count,
            date=date,
            reason=f"存在 {malformed_count} 行格式异常数据（非表头），整日判为失败",
        )

    return DailyParseResult(records=records, day_failed=False, date=date)


def _daily_archive_url(symbol: str, date: datetime) -> str:
    date_str = date.strftime("%Y-%m-%d")
    path = DAILY_KLINE_PATH_TEMPLATE.format(symbol=symbol, date=date_str)
    return f"{DATA_VISION_BASE_URL}{path}"


def _checksum_url(symbol: str, date: datetime) -> str:
    date_str = date.strftime("%Y-%m-%d")
    path = CHECKSUM_PATH_TEMPLATE.format(symbol=symbol, date=date_str)
    return f"{DATA_VISION_BASE_URL}{path}"


def _download_bytes(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        raise BackfillDownloadError(
            f"下载失败：{url}（HTTP {exc.code}）。"
        ) from exc
    except urllib.error.URLError as exc:
        raise BackfillDownloadError(f"网络错误：{url}（{exc.reason}）") from exc


def _extract_csv_text_from_zip(zip_bytes: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        csv_names = [n for n in zf.namelist() if n.endswith(".csv")]
        if not csv_names:
            raise BackfillDownloadError("归档中未找到 CSV 文件")
        with zf.open(csv_names[0]) as csv_file:
            return io.TextIOWrapper(csv_file, encoding="utf-8").read()


class HistoricalBackfiller:
    """BTC/ETH 1 分钟 K 线历史回补器（基于 Binance Data Vision 每日归档）。"""

    def __init__(self, availability_delay_seconds: int = DEFAULT_AVAILABILITY_DELAY_SECONDS):
        self._availability_delay_seconds = availability_delay_seconds

    def fetch_daily_archive(self, symbol: str, date: datetime) -> list[CryptoOhlcv1m]:
        """下载并解析指定交易对在指定 UTC 日期的全部 1 分钟 K 线。

        流程：下载 zip → 下载 .CHECKSUM → 校验 SHA256 → 解压 → 解析 CSV。
        任何一步失败都会抛出异常，不返回部分/不完整的数据。

        Args:
            symbol: 交易对代码，如 "BTCUSDT"。
            date: 目标 UTC 日期（时间部分会被忽略，只取年月日）。

        Returns:
            该日全部 1 分钟 K 线记录列表，quality_flag 均为 BACKFILLED。

        Raises:
            BackfillDownloadError: 下载失败、校验和不一致、或该日数据存在
                格式异常行（整日判为失败）。
        """
        zip_bytes = _download_bytes(_daily_archive_url(symbol, date))

        try:
            checksum_text = _download_bytes(_checksum_url(symbol, date)).decode("utf-8")
        except BackfillDownloadError as exc:
            raise BackfillDownloadError(
                f"无法下载 .CHECKSUM 文件进行校验，拒绝使用未经校验的数据：{exc}"
            ) from exc

        if not verify_sha256_checksum(zip_bytes, checksum_text):
            raise BackfillDownloadError(
                f"SHA256 校验和不一致：{symbol} {date.strftime('%Y-%m-%d')}，"
                "该日数据判为失败，不使用。"
            )

        csv_text = _extract_csv_text_from_zip(zip_bytes)
        received_at = utcnow()

        parse_result = parse_daily_csv_text(
            csv_text, symbol, received_at, date, self._availability_delay_seconds
        )
        if parse_result.day_failed:
            raise BackfillDownloadError(
                f"{symbol} {date.strftime('%Y-%m-%d')} 解析失败：{parse_result.reason}"
            )

        return parse_result.records

    def fetch_range(
        self, symbol: str, start_date: datetime, end_date: datetime
    ) -> BackfillRangeResult:
        """回补指定日期范围内（含首尾）全部可获取的每日归档数据。

        不吞异常：任何一天失败都会被记录为 DayFailure 并收集到
        BackfillRangeResult.failed_days 里，不会让单日异常中断整体流程，
        也不会静默丢弃失败信息——调用方可以据此知道哪些日期需要人工关注
        或重试。

        Args:
            symbol: 交易对代码。
            start_date: 起始 UTC 日期（含）。
            end_date: 结束 UTC 日期（含）。

        Returns:
            BackfillRangeResult，包含成功的记录（按 event_time 升序）与
            失败日期列表。
        """
        all_records: list[CryptoOhlcv1m] = []
        failed_days: list[DayFailure] = []

        current = start_date
        while current.date() <= end_date.date():
            try:
                daily_records = self.fetch_daily_archive(symbol, current)
                all_records.extend(daily_records)
            except BackfillDownloadError as exc:
                logger.error("%s %s 回补失败：%s", symbol, current.strftime("%Y-%m-%d"), exc)
                failed_days.append(DayFailure(date=current, reason=str(exc)))
            except Exception as exc:  # noqa: BLE001 - 这里要兜住一切异常，不让单日问题中断整体
                logger.error("%s %s 回补时发生未预期异常：%s", symbol, current.strftime("%Y-%m-%d"), exc)
                failed_days.append(DayFailure(date=current, reason=f"未预期异常：{exc}"))
            current += timedelta(days=1)

        all_records.sort(key=lambda r: r.event_time)
        return BackfillRangeResult(records=all_records, failed_days=failed_days)
