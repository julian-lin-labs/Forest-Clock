"""
数据质量检查：K 线缺失、重复、乱序、极端跳变、成交量异常检测。

对应基线 Phase 1 交付物 4：
    "检测缺失 K 线、重复、乱序、极端跳变、成交量异常；每次运行输出一份质量摘要，
     每个问题写入 quality_flag。"

本模块只做"检测与报告"，不做"自动修复"——修复（如缺口回补）是 ingest 层的职责，
quality 模块发现问题后，由上层调用方决定是否触发回补，保持单一职责。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from common.schema import CryptoOhlcv1m, QualityFlag

# 收盘价相邻两根 K 线跳变超过此比例，视为"极端跳变"需要人工关注
# （不代表一定是错误数据，加密货币确实会有短时剧烈波动，这里只是标记可疑）。
DEFAULT_EXTREME_MOVE_THRESHOLD = 0.20  # 20%

# 成交量相对该 symbol 近期中位数的倍数超过此值，标记为"成交量异常"
DEFAULT_VOLUME_OUTLIER_MULTIPLIER = 10.0


@dataclass
class QualityIssue:
    """单条质量问题记录。"""

    issue_type: str  # "missing_gap" / "duplicate" / "out_of_order" / "extreme_move" / "volume_outlier"
    description: str
    event_time: datetime | None = None
    extra: dict = field(default_factory=dict)


@dataclass
class QualitySummary:
    """一次质量检查运行的摘要报告。"""

    symbol: str
    total_records: int
    issues: list[QualityIssue] = field(default_factory=list)

    @property
    def issue_count(self) -> int:
        return len(self.issues)

    def by_type(self, issue_type: str) -> list[QualityIssue]:
        return [i for i in self.issues if i.issue_type == issue_type]

    def to_report_dict(self) -> dict:
        """转换为可直接打印/写入日志的摘要字典（命令行报告用）。"""
        type_counts: dict[str, int] = {}
        for issue in self.issues:
            type_counts[issue.issue_type] = type_counts.get(issue.issue_type, 0) + 1
        return {
            "symbol": self.symbol,
            "total_records": self.total_records,
            "total_issues": self.issue_count,
            "issue_counts_by_type": type_counts,
        }


def check_missing_bars(
    records: list[CryptoOhlcv1m], expected_interval: timedelta = timedelta(minutes=1)
) -> list[QualityIssue]:
    """检测时间序列中缺失的 K 线（两条记录之间的时间间隔大于预期周期）。

    要求 records 已按 event_time 升序排列。
    """
    issues: list[QualityIssue] = []
    for prev, curr in zip(records, records[1:]):
        gap = curr.event_time - prev.event_time
        if gap > expected_interval:
            missing_count = int(gap / expected_interval) - 1
            issues.append(
                QualityIssue(
                    issue_type="missing_gap",
                    description=(
                        f"{prev.event_time.isoformat()} 到 {curr.event_time.isoformat()} "
                        f"之间缺失约 {missing_count} 根 K 线"
                    ),
                    event_time=curr.event_time,
                    extra={"missing_count": missing_count, "gap_seconds": gap.total_seconds()},
                )
            )
    return issues


def check_duplicates(records: list[CryptoOhlcv1m]) -> list[QualityIssue]:
    """检测相同 event_time 出现多次的重复记录。"""
    seen: dict[datetime, int] = {}
    for r in records:
        seen[r.event_time] = seen.get(r.event_time, 0) + 1

    issues: list[QualityIssue] = []
    for event_time, count in seen.items():
        if count > 1:
            issues.append(
                QualityIssue(
                    issue_type="duplicate",
                    description=f"event_time={event_time.isoformat()} 出现 {count} 次重复记录",
                    event_time=event_time,
                    extra={"duplicate_count": count},
                )
            )
    return issues


def check_out_of_order(records: list[CryptoOhlcv1m]) -> list[QualityIssue]:
    """检测时间乱序（输入列表未按 event_time 严格升序排列）。"""
    issues: list[QualityIssue] = []
    for prev, curr in zip(records, records[1:]):
        if curr.event_time < prev.event_time:
            issues.append(
                QualityIssue(
                    issue_type="out_of_order",
                    description=(
                        f"记录乱序：{curr.event_time.isoformat()} 出现在 "
                        f"{prev.event_time.isoformat()} 之后，但时间更早"
                    ),
                    event_time=curr.event_time,
                )
            )
    return issues


def check_extreme_moves(
    records: list[CryptoOhlcv1m],
    threshold: float = DEFAULT_EXTREME_MOVE_THRESHOLD,
) -> list[QualityIssue]:
    """检测相邻两根 K 线收盘价变动幅度超过阈值的极端跳变。"""
    issues: list[QualityIssue] = []
    for prev, curr in zip(records, records[1:]):
        if prev.close <= 0:
            continue
        pct_change = abs(curr.close - prev.close) / prev.close
        if pct_change > threshold:
            issues.append(
                QualityIssue(
                    issue_type="extreme_move",
                    description=(
                        f"{curr.event_time.isoformat()} 收盘价较上一根跳变 "
                        f"{pct_change:.2%}（超过阈值 {threshold:.0%}）"
                    ),
                    event_time=curr.event_time,
                    extra={"pct_change": pct_change},
                )
            )
    return issues


def check_volume_outliers(
    records: list[CryptoOhlcv1m],
    multiplier: float = DEFAULT_VOLUME_OUTLIER_MULTIPLIER,
) -> list[QualityIssue]:
    """检测成交量相对中位数异常偏高的记录（简单中位数倍数法，Phase 1 够用）。"""
    if len(records) < 3:
        return []

    volumes = sorted(r.volume for r in records)
    mid = len(volumes) // 2
    median_volume = (
        volumes[mid] if len(volumes) % 2 == 1 else (volumes[mid - 1] + volumes[mid]) / 2
    )
    if median_volume <= 0:
        return []

    issues: list[QualityIssue] = []
    for r in records:
        if r.volume > median_volume * multiplier:
            issues.append(
                QualityIssue(
                    issue_type="volume_outlier",
                    description=(
                        f"{r.event_time.isoformat()} 成交量 {r.volume} 超过中位数 "
                        f"{median_volume:.4f} 的 {multiplier} 倍"
                    ),
                    event_time=r.event_time,
                    extra={"volume": r.volume, "median_volume": median_volume},
                )
            )
    return issues


def run_quality_checks(
    symbol: str,
    records: list[CryptoOhlcv1m],
    expected_interval: timedelta = timedelta(minutes=1),
) -> QualitySummary:
    """对给定记录集合运行全部质量检查，返回汇总报告。

    注意：传入的 records 应已按 event_time 排序（out_of_order 检查会指出
    若未排序时发现的问题，但其余检查假设基本有序以得出有意义的结果）。
    """
    issues: list[QualityIssue] = []
    issues.extend(check_out_of_order(records))
    issues.extend(check_duplicates(records))

    sorted_records = sorted(records, key=lambda r: r.event_time)
    issues.extend(check_missing_bars(sorted_records, expected_interval))
    issues.extend(check_extreme_moves(sorted_records))
    issues.extend(check_volume_outliers(sorted_records))

    return QualitySummary(symbol=symbol, total_records=len(records), issues=issues)


def apply_quality_flags(
    records: list[CryptoOhlcv1m], summary: QualitySummary
) -> list[CryptoOhlcv1m]:
    """根据质量检查结果，把存在问题的记录的 quality_flag 更新为对应标记。

    由于 CryptoOhlcv1m 是不可变 dataclass（frozen=True），本函数返回一份
    新的记录列表，而不是原地修改。

    标记优先级：duplicate_resolved > suspect_outlier（跳变/成交量异常）> 原值。
    一条记录若同时触发多种问题，只保留优先级最高的一个 flag（quality_flag
    字段设计为单值枚举，不支持多值叠加，复合问题的完整细节应参考质量摘要日志）。
    """
    flagged_event_times: dict[datetime, QualityFlag] = {}

    for issue in summary.issues:
        if issue.event_time is None:
            continue
        if issue.issue_type == "duplicate":
            flagged_event_times[issue.event_time] = QualityFlag.DUPLICATE_RESOLVED
        elif issue.issue_type in ("extreme_move", "volume_outlier"):
            if flagged_event_times.get(issue.event_time) != QualityFlag.DUPLICATE_RESOLVED:
                flagged_event_times[issue.event_time] = QualityFlag.SUSPECT_OUTLIER

    result = []
    for r in records:
        new_flag = flagged_event_times.get(r.event_time, r.quality_flag)
        if new_flag != r.quality_flag:
            result.append(_replace_quality_flag(r, new_flag))
        else:
            result.append(r)
    return result


def _replace_quality_flag(record: CryptoOhlcv1m, new_flag: QualityFlag) -> CryptoOhlcv1m:
    """返回一份 quality_flag 被替换的新记录（因 CryptoOhlcv1m 是 frozen dataclass）。"""
    from dataclasses import replace

    return replace(record, quality_flag=new_flag)
