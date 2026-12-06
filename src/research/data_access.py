"""
Phase 2 研究模块的 PIT 数据读取入口（对应 docs/time_spec.md 的查询层约束）。

设计要点：
1. 不自己写 SQL 时间过滤——一律通过 storage.layered_storage.StorageLayer 的
   query_clean_ohlcv() / query_raw_derivatives() 读数据（它们已经做了
   `available_at <= :as_of` 过滤）。
2. 回测在很多个时间步上重复取数时，不会每一步都重新触发一次 DuckDB 扫描：
   先用一次性查询把整个回测区间的数据全部读入内存（仍然只取
   `available_at <= 区间右端点` 的数据，不读入任何理论上"未来才可见"的行），
   再在内存中按每个时间步 t 做二次 PIT 过滤 + assert_no_lookahead 断言。
   这样兼顾了性能（避免 N 次重复扫描 Parquet）和正确性（每一步仍然有独立的
   未来数据断言，不是只信任"查询层已经过滤过一次"）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import duckdb

from common.time_utils import assert_no_lookahead, filter_available_as_of
from storage.layered_storage import StorageLayer


@dataclass(frozen=True)
class OhlcvBar:
    """一根 1 分钟 K 线的最小只读视图（仅含研究模块需要的字段）。"""

    event_time: datetime
    available_at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class FundingPayment:
    """一条资金费率结算记录的最小只读视图。"""

    event_time: datetime
    available_at: datetime
    funding_rate: float


def _relation_to_ohlcv_bars(relation: "duckdb.DuckDBPyRelation") -> list[OhlcvBar]:
    rows = relation.fetchall()
    columns = [desc[0] for desc in relation.description]
    idx = {name: i for i, name in enumerate(columns)}
    # 存储层约定（见 common/schema.py 的 to_naive_utc）：DuckDB/Parquet 里存的是
    # 裸时间（无 tzinfo），但数值语义上始终是 UTC。这里取出后立刻补回
    # tzinfo=timezone.utc，否则下游任何调用 common/time_utils 的函数（ensure_utc
    # 等）都会因为"裸时间"而拒绝——Phase 2 从未触发这个问题是因为
    # run_signal_backtest 本身不调用这些时区校验函数；Phase 3 的
    # research.validation.bars_as_of 是第一个真正触发校验的调用路径。
    return [
        OhlcvBar(
            event_time=row[idx["event_time"]].replace(tzinfo=timezone.utc),
            available_at=row[idx["available_at"]].replace(tzinfo=timezone.utc),
            open=row[idx["open"]],
            high=row[idx["high"]],
            low=row[idx["low"]],
            close=row[idx["close"]],
            volume=row[idx["volume"]],
        )
        for row in rows
    ]


def _relation_to_funding_payments(relation: "duckdb.DuckDBPyRelation") -> list[FundingPayment]:
    rows = relation.fetchall()
    columns = [desc[0] for desc in relation.description]
    idx = {name: i for i, name in enumerate(columns)}
    # 同 _relation_to_ohlcv_bars：补回 UTC 时区标记。
    return [
        FundingPayment(
            event_time=row[idx["event_time"]].replace(tzinfo=timezone.utc),
            available_at=row[idx["available_at"]].replace(tzinfo=timezone.utc),
            funding_rate=row[idx["value"]],
        )
        for row in rows
    ]


def load_ohlcv_bars_for_backtest(
    storage: StorageLayer,
    symbol: str,
    as_of_end: datetime,
) -> list[OhlcvBar]:
    """一次性加载某个 symbol 在截止时间 as_of_end 之前全部"理论可见"的 K 线。

    这不是绕开 PIT 过滤的捷径——`as_of_end` 必须是整个回测区间里会用到的
    最晚时间步，所有早于它被查出来的行都满足 `available_at <= as_of_end`，
    因此对任何更早的时间步 t（t <= as_of_end）而言，再用
    `filter_available_as_of(bars, as_of=t)` 做内存二次过滤仍然是合法的
    （不会引入任何 `available_at > t` 的行，因为这些行在第一次查询时就
    已经被排除在 as_of_end 的边界之外）。

    调用方（回测循环）仍然必须对每个时间步的过滤结果调用一次
    assert_no_lookahead 做防御性断言，不能因为"查询层已经做过一次"就跳过。
    """
    relation = storage.query_clean_ohlcv(symbol, as_of=as_of_end)
    bars = _relation_to_ohlcv_bars(relation)
    bars.sort(key=lambda b: b.event_time)
    return bars


def load_funding_payments_for_backtest(
    storage: StorageLayer,
    symbol: str,
    as_of_end: datetime,
) -> list[FundingPayment]:
    """一次性加载某个 symbol 在截止时间 as_of_end 之前全部"理论可见"的资金费率结算记录。

    与 load_ohlcv_bars_for_backtest 同理：一次查询覆盖整个回测区间，
    调用方在内存中按时间步做二次 PIT 过滤与断言。
    """
    relation = storage.query_raw_derivatives(symbol, "funding_rate", as_of=as_of_end)
    payments = _relation_to_funding_payments(relation)
    payments.sort(key=lambda p: p.event_time)
    return payments


def bars_as_of(bars: list[OhlcvBar], as_of: datetime) -> list[OhlcvBar]:
    """从已加载到内存的 bars 中，按 PIT 规则过滤出截止时间 as_of 可见的子集。

    每次调用都会执行 assert_no_lookahead 断言——即使上游一次性查询已经把
    available_at 过滤过一遍，这里仍然独立校验一次，防止未来有人改坏了
    load_ohlcv_bars_for_backtest 的截止时间参数却没人发现。
    """
    visible = filter_available_as_of(
        bars, as_of, available_at_getter=lambda b: b.available_at
    )
    assert_no_lookahead(visible, as_of, available_at_getter=lambda b: b.available_at)
    return visible


def funding_payments_as_of(
    payments: list[FundingPayment], as_of: datetime
) -> list[FundingPayment]:
    """同 bars_as_of，但用于资金费率结算记录。"""
    visible = filter_available_as_of(
        payments, as_of, available_at_getter=lambda p: p.available_at
    )
    assert_no_lookahead(visible, as_of, available_at_getter=lambda p: p.available_at)
    return visible
