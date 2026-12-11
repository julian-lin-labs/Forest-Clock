"""
时间一致性（Point-in-Time）核心工具。

本模块是 docs/time_spec.md 规定的"统一时间过滤辅助函数"的唯一实现入口。
任何需要按 available_at 过滤数据的代码，都必须通过本模块的函数完成，
禁止在各业务模块中各自重新实现一遍过滤逻辑。

核心规则（见 docs/time_spec.md 第 1 节）：
    在任意时刻 t，只能使用满足 available_at <= t 的数据行。
    边界条件：available_at == t 的记录应被包含（闸门是 <=，不是 <）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Sequence, TypeVar

T = TypeVar("T")


class NaiveDatetimeError(ValueError):
    """当传入的 datetime 缺少时区信息（naive datetime）时抛出。

    本系统所有时间字段必须显式带时区（UTC），裸时间（naive datetime）
    是最常见的时间 bug 来源之一，因此在入口处强制拒绝。
    """


def ensure_utc(dt: datetime) -> datetime:
    """校验并返回一个 UTC 时区的 datetime。

    Args:
        dt: 待校验的 datetime，必须带时区信息。

    Returns:
        转换为 UTC 时区的 datetime（若已经是 UTC 则原样返回等价值）。

    Raises:
        NaiveDatetimeError: 当 dt 没有时区信息（tzinfo is None）时。
    """
    if dt.tzinfo is None:
        raise NaiveDatetimeError(
            f"检测到裸时间（无时区信息）：{dt!r}。"
            "Forest Clock 要求所有时间字段显式带时区（标准为 UTC），"
            "请在构造 datetime 时附加 tzinfo=timezone.utc。"
        )
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class PointInTimeRecord:
    """一条带有 available_at 字段的通用数据记录的最小协议表示。

    实际业务数据（如 crypto_ohlcv_1m 的一行）往往是 dict 或 DataFrame 的一行，
    而不会直接用这个类；这个类主要用于测试与类型提示中表达"任何记录只要有
    available_at 字段即可被过滤"的概念。真实过滤函数 `filter_available_as_of`
    对输入的要求见该函数的文档字符串。
    """

    available_at: datetime
    payload: object = None


def filter_available_as_of(
    records: Iterable[T],
    as_of: datetime,
    *,
    available_at_getter=lambda r: r.available_at,
) -> list[T]:
    """按 Point-in-Time 规则过滤记录：只保留 available_at <= as_of 的记录。

    这是 docs/time_spec.md 规定的唯一合法时间过滤入口。所有需要模拟"在时刻 t
    只能看到当时已公开数据"的场景（回测、特征计算、信号生成）都必须调用本函数，
    而不是自行用 event_time 或其他字段做比较。

    Args:
        records: 待过滤的记录集合，每条记录需能通过 available_at_getter 取出
            一个带时区的 datetime。
        as_of: 截止时间 t，必须带时区信息（建议用 UTC）。
        available_at_getter: 从单条记录中提取 available_at 字段的函数，
            默认假设记录是带 .available_at 属性的对象（如 PointInTimeRecord
            或 dataclass/NamedTuple）。若记录是 dict，可传入
            `lambda r: r["available_at"]`。

    Returns:
        按输入顺序保留下来的、满足 available_at <= as_of 的记录列表
        （边界相等的记录会被保留，闸门是 <=）。

    Raises:
        NaiveDatetimeError: 当 as_of 或任意记录的 available_at 缺少时区信息时。
    """
    cutoff = ensure_utc(as_of)
    result: list[T] = []
    for record in records:
        raw_available_at = available_at_getter(record)
        available_at = ensure_utc(raw_available_at)
        if available_at <= cutoff:
            result.append(record)
    return result


def assert_no_lookahead(
    records: Sequence[T],
    as_of: datetime,
    *,
    available_at_getter=lambda r: r.available_at,
) -> None:
    """断言给定记录集合中不存在任何前视偏差（look-ahead bias）。

    即：records 中不应存在 available_at > as_of 的记录。用于在管道的关键节点
    （如回测引擎读取某个时间窗口的数据后）做防御性校验，一旦发现违规立即抛错，
    而不是让错误静默传播到回测结果里。

    Args:
        records: 待校验的记录集合（通常是某次查询/过滤后的结果）。
        as_of: 截止时间 t。
        available_at_getter: 同 filter_available_as_of。

    Raises:
        AssertionError: 当发现任意一条记录的 available_at > as_of 时，
            错误信息中包含违规记录的数量与截止时间，便于排查。
    """
    cutoff = ensure_utc(as_of)
    violations = [
        record
        for record in records
        if ensure_utc(available_at_getter(record)) > cutoff
    ]
    if violations:
        raise AssertionError(
            f"检测到前视偏差（look-ahead bias）：在截止时间 {cutoff.isoformat()} 之前，"
            f"发现 {len(violations)} 条记录的 available_at 晚于截止时间，"
            "这些数据在当时理论上尚不可见，不得用于该时刻的决策。"
        )
