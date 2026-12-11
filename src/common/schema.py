"""
统一数据模型（Schema）定义。

对应 docs/data_dictionary.md 的字段规范，作为 Python 侧的唯一事实来源：
任何写入 Raw/Clean 层的记录都应该是这里定义的 dataclass 实例，
避免各模块各自用裸 dict 拼字段导致字段名漂移。
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from enum import Enum


def to_naive_utc(dt: datetime) -> datetime:
    """把带时区的 datetime 转换为"去掉 tzinfo 但数值已换算为 UTC"的裸 datetime。

    存储层内部约定：写入 Parquet 的时间字段统一是不带时区标记的裸 datetime，
    但数值本身始终是 UTC（语义上仍满足 docs/time_spec.md 的 UTC 要求）。
    这是为了规避 DuckDB 的 TIMESTAMP WITH TIME ZONE 类型与 pyarrow 的
    timestamp[tz=UTC] 类型在跨库比较/过滤时的已知兼容性问题（两者在类型
    推断和隐式转换上容易出现"看起来相等却比较失配"的情况）。调用方
    （如查询层的 as_of 参数）传入带时区的时间也应先经过本函数转换后再比较。
    """
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


class AssetClass(str, Enum):
    """资产大类枚举，对应 data_dictionary.md §1.2。"""

    CRYPTO = "crypto"
    US_EQUITY = "us_equity"


class QualityFlag(str, Enum):
    """数据质量标记枚举，对应 data_dictionary.md §1.3。"""

    OK = "ok"
    BACKFILLED = "backfilled"
    GAP_FILLED = "gap_filled"
    DUPLICATE_RESOLVED = "duplicate_resolved"
    SUSPECT_OUTLIER = "suspect_outlier"
    EXCHANGE_TIME_MISSING = "exchange_time_missing"
    REVISED = "revised"


class DerivativeMetricType(str, Enum):
    """衍生品指标类型枚举，对应 crypto_derivatives 表的 metric_type。"""

    FUNDING_RATE = "funding_rate"
    OPEN_INTEREST = "open_interest"


def utcnow() -> datetime:
    """返回当前 UTC 时间（带时区信息）。"""
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class CryptoOhlcv1m:
    """对应 crypto_ohlcv_1m 表的一行记录（见 data_dictionary.md §2.1）。"""

    event_time: datetime
    exchange_time: datetime
    received_at: datetime
    available_at: datetime
    ingested_at: datetime
    asset_class: AssetClass
    symbol: str
    source: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    quote_volume: float
    trade_count: int
    quality_flag: QualityFlag

    def to_record(self) -> dict:
        """转换为可直接写入 Parquet/DuckDB 的扁平字典（枚举转为其字符串值）。"""
        d = asdict(self)
        for field_name in (
            "event_time", "exchange_time", "received_at", "available_at", "ingested_at",
        ):
            d[field_name] = to_naive_utc(d[field_name])
        d["asset_class"] = self.asset_class.value
        d["quality_flag"] = self.quality_flag.value
        return d


@dataclass(frozen=True)
class CryptoDerivative:
    """对应 crypto_derivatives 表的一行记录（见 data_dictionary.md §2.2）。"""

    event_time: datetime
    exchange_time: datetime
    received_at: datetime
    available_at: datetime
    ingested_at: datetime
    asset_class: AssetClass
    symbol: str
    source: str
    metric_type: DerivativeMetricType
    value: float
    quality_flag: QualityFlag

    def to_record(self) -> dict:
        d = asdict(self)
        for field_name in (
            "event_time", "exchange_time", "received_at", "available_at", "ingested_at",
        ):
            d[field_name] = to_naive_utc(d[field_name])
        d["asset_class"] = self.asset_class.value
        d["metric_type"] = self.metric_type.value
        d["quality_flag"] = self.quality_flag.value
        return d


# ---------------------------------------------------------------------------
# V1.1 预留：美股表结构（仅定义，Phase 0/1 不使用、不创建实体表）。
# 对应 data_dictionary.md §3，这里提前给出 Python 侧字段定义，
# 验证"数据字典能无改动容纳 V1.1 表"这一验收标准在代码层面同样成立。
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UsEquityDaily:
    """对应 us_equity_daily 表（见 data_dictionary.md §3.1）。V1.1 预留，暂不使用。"""

    event_time: datetime
    exchange_time: datetime
    received_at: datetime
    available_at: datetime
    ingested_at: datetime
    asset_class: AssetClass
    symbol: str
    source: str
    trading_date: str  # ISO date string，如 "2026-12-01"
    open: float
    high: float
    low: float
    close: float
    adj_close: float
    volume: int
    quality_flag: QualityFlag


@dataclass(frozen=True)
class UsEquityFundamentals:
    """对应 us_equity_fundamentals 表（见 data_dictionary.md §3.3）。V1.1 预留，暂不使用。"""

    event_time: datetime
    received_at: datetime
    available_at: datetime  # 必须是 SEC EDGAR 实际披露时间，不得用报告期末日期
    ingested_at: datetime
    asset_class: AssetClass
    symbol: str
    source: str
    fiscal_period: str
    filing_type: str
    metric_name: str
    value: float
    quality_flag: QualityFlag
