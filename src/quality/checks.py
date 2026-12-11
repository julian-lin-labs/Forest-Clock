"""
数据质量检查：K 线缺失、重复、乱序、极端跳变、成交量异常检测，以及非法 OHLC 隔离。

对应基线 Phase 1 交付物 4：
    "检测缺失 K 线、重复、乱序、极端跳变、成交量异常；每次运行输出一份质量摘要，
     每个问题写入 quality_flag。"

本次修复（Phase 1 fix review，二）重新定义了异常处理三类（写入 docs/quality_spec.md）：
1. **隔离，不进 Clean**：最高价低于开盘/收盘价、最低价高于开盘/收盘价、
   任一价格不大于 0、成交量为负——这些是物理上不可能的 OHLC 组合，
   由 validate_ohlc_integrity() 识别并隔离，不参与后续任何打标/统计。
2. **打标保留，进 Clean**：extreme_move、volume_outlier、revised、
   backfilled、duplicate_resolved——这些记录仍然是"看起来真实"的市场数据，
   只是需要下游在使用时留意，quality_flag 必须真实落盘（由
   apply_quality_flags() 完成，调用方必须用它返回的记录写入 Clean，
   不能只打印摘要）。
3. **不打标**：out_of_order（排序后处理，摘要计数）、missing_gap（列入摘要
   并写缺口清单供补数，不是单条记录的字段问题，没有单条记录可打标）。

质量检查执行时应针对"整日分区"而非单次新拉的批次，才能发现跨批次缺口——
这由 run_quality_checks_on_partition() 实现，从存储层读取该 symbol+日期的
全部 Clean 记录后再检查，而不是只看本次 ingest 调用传入的新记录。

阈值可通过 configs/quality_thresholds.yaml 按 symbol 配置，见
load_quality_thresholds()。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

import yaml

from common.schema import CryptoOhlcv1m, QualityFlag

logger = logging.getLogger(__name__)

# 默认阈值（当 configs/quality_thresholds.yaml 不存在，或某个 symbol 未配置时使用）。
DEFAULT_EXTREME_MOVE_THRESHOLD = 0.20  # 20%
DEFAULT_VOLUME_OUTLIER_MULTIPLIER = 10.0

# 修复（2026-12-05，04:38 缺口/5 行 quality_flag 差异排查发现）：
# 该路径曾是相对路径 "configs/quality_thresholds.yaml"，os.path.exists() 直接
# 按进程当前工作目录解析。24h 实验运行时 WorkingDirectory=code/src，该相对路径
# 在 src/configs/ 下不存在，导致静默 fallback 到内置默认阈值（10.0x），且没有
# 任何日志或报错提示——ETHUSDT 实际配置的 12.0x 全程未生效。
# 现改为基于本模块文件位置解析为绝对路径（相对于仓库根目录 configs/），不再
# 依赖进程的当前工作目录，无论从哪个目录启动都能定位到同一份配置文件。
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_QUALITY_THRESHOLDS_PATH = os.path.join(
    _REPO_ROOT, "configs", "quality_thresholds.yaml"
)


@dataclass
class QualityThresholds:
    """单个 symbol 的质量检查阈值集合。"""

    extreme_move_threshold: float = DEFAULT_EXTREME_MOVE_THRESHOLD
    volume_outlier_multiplier: float = DEFAULT_VOLUME_OUTLIER_MULTIPLIER
    expected_interval_minutes: int = 1


def load_quality_thresholds(
    symbol: str, config_path: str = DEFAULT_QUALITY_THRESHOLDS_PATH
) -> QualityThresholds:
    """从 configs/quality_thresholds.yaml 加载指定 symbol 的阈值配置。

    配置文件格式示例：
        default:
          extreme_move_threshold: 0.20
          volume_outlier_multiplier: 10.0
          expected_interval_minutes: 1
        BTCUSDT:
          extreme_move_threshold: 0.15
        ETHUSDT:
          extreme_move_threshold: 0.25
          volume_outlier_multiplier: 8.0

    未配置的字段回退到 "default" 段；"default" 段也缺失的字段回退到
    QualityThresholds 的 dataclass 默认值；配置文件整个不存在时，直接
    返回全默认值（不报错，保证在没有配置文件的环境里也能正常工作）。
    """
    if not os.path.exists(config_path):
        logger.warning(
            "质量阈值配置文件未找到（路径=%s），所有 symbol 将使用内置默认阈值 "
            "(extreme_move_threshold=%.2f, volume_outlier_multiplier=%.1f)。"
            "若期望加载自定义配置，请检查该路径是否正确。",
            config_path,
            DEFAULT_EXTREME_MOVE_THRESHOLD,
            DEFAULT_VOLUME_OUTLIER_MULTIPLIER,
        )
        return QualityThresholds()

    with open(config_path, encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    default_section = config.get("default", {})
    symbol_section = config.get(symbol, {})

    merged = {**default_section, **symbol_section}

    thresholds = QualityThresholds(
        extreme_move_threshold=merged.get(
            "extreme_move_threshold", DEFAULT_EXTREME_MOVE_THRESHOLD
        ),
        volume_outlier_multiplier=merged.get(
            "volume_outlier_multiplier", DEFAULT_VOLUME_OUTLIER_MULTIPLIER
        ),
        expected_interval_minutes=merged.get("expected_interval_minutes", 1),
    )
    logger.info(
        "质量阈值配置已加载（路径=%s, symbol=%s）：extreme_move_threshold=%.2f, "
        "volume_outlier_multiplier=%.1f, expected_interval_minutes=%d",
        config_path,
        symbol,
        thresholds.extreme_move_threshold,
        thresholds.volume_outlier_multiplier,
        thresholds.expected_interval_minutes,
    )
    return thresholds


@dataclass
class QualityIssue:
    """单条质量问题记录。"""

    issue_type: str
    description: str
    event_time: datetime | None = None
    extra: dict = field(default_factory=dict)


@dataclass
class QualitySummary:
    """一次质量检查运行的摘要报告。"""

    symbol: str
    total_records: int
    issues: list = field(default_factory=list)
    quarantined_count: int = 0

    @property
    def issue_count(self) -> int:
        return len(self.issues)

    def by_type(self, issue_type: str) -> list:
        return [i for i in self.issues if i.issue_type == issue_type]

    def to_report_dict(self) -> dict:
        type_counts: dict[str, int] = {}
        for issue in self.issues:
            type_counts[issue.issue_type] = type_counts.get(issue.issue_type, 0) + 1
        return {
            "symbol": self.symbol,
            "total_records": self.total_records,
            "total_issues": self.issue_count,
            "issue_counts_by_type": type_counts,
            "quarantined_count": self.quarantined_count,
        }


# ---------------------------------------------------------------------------
# 第一类：隔离，不进 Clean
# ---------------------------------------------------------------------------


def validate_ohlc_integrity(
    records: list[CryptoOhlcv1m],
) -> tuple[list[CryptoOhlcv1m], list[CryptoOhlcv1m]]:
    """检测物理上不可能的 OHLC 组合，隔离这些记录。

    隔离条件（任一满足即隔离）：
    - high < open 或 high < close（最高价低于开盘或收盘价）
    - low > open 或 low > close（最低价高于开盘或收盘价）
    - open <= 0 或 high <= 0 或 low <= 0 或 close <= 0（任一价格不大于 0）
    - volume < 0（成交量为负）

    Args:
        records: 待校验的记录列表。

    Returns:
        (合法记录列表, 被隔离记录列表)，两者加起来等于输入长度，顺序保持。
    """
    valid: list[CryptoOhlcv1m] = []
    quarantined: list[CryptoOhlcv1m] = []

    for r in records:
        is_invalid = (
            r.high < r.open
            or r.high < r.close
            or r.low > r.open
            or r.low > r.close
            or r.open <= 0
            or r.high <= 0
            or r.low <= 0
            or r.close <= 0
            or r.volume < 0
        )
        if is_invalid:
            quarantined.append(r)
        else:
            valid.append(r)

    if quarantined:
        logger.warning(
            "隔离 %d 条非法 OHLC 记录（high/low/价格<=0/成交量为负）。",
            len(quarantined),
        )

    return valid, quarantined


# ---------------------------------------------------------------------------
# 检测函数（在已通过 OHLC 合法性校验的记录集合上运行）
# ---------------------------------------------------------------------------


def check_missing_bars(
    records: list[CryptoOhlcv1m], expected_interval: timedelta = timedelta(minutes=1)
) -> list[QualityIssue]:
    """检测时间序列中缺失的 K 线。要求 records 已按 event_time 升序排列。"""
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
                    extra={
                        "missing_count": missing_count,
                        "gap_seconds": gap.total_seconds(),
                        "gap_start": prev.event_time.isoformat(),
                        "gap_end": curr.event_time.isoformat(),
                    },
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
    """检测时间乱序（输入列表未按 event_time 严格升序排列）。

    out_of_order 本身不打标到单条记录（排序后处理，摘要计数），但
    apply_quality_flags() 仍需要知道哪些记录涉及乱序，以便在摘要里完整
    统计——即便最终 quality_flag 不改变这些记录。
    """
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
    """检测成交量相对中位数异常偏高的记录。"""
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


def check_revised_values(
    previous_records_by_event_time: dict[datetime, CryptoOhlcv1m],
    new_records: list[CryptoOhlcv1m],
) -> list[QualityIssue]:
    """检测同一 (symbol, event_time) 键在不同采集批次之间数值发生变化（revised）。

    对应修复要求一.1：同一键多次采集数值不一致时，quality_flag 记为 revised
    并写日志，不静默覆盖。本函数只做检测，真正的"保留哪个值、如何标记"由
    storage 层的 materialize_clean_ohlcv 结合本函数的结果执行。
    """
    issues: list[QualityIssue] = []
    for new_record in new_records:
        old_record = previous_records_by_event_time.get(new_record.event_time)
        if old_record is None:
            continue
        if (
            old_record.open != new_record.open
            or old_record.high != new_record.high
            or old_record.low != new_record.low
            or old_record.close != new_record.close
            or old_record.volume != new_record.volume
        ):
            issues.append(
                QualityIssue(
                    issue_type="revised",
                    description=(
                        f"{new_record.event_time.isoformat()} 的数值在重复采集后发生变化："
                        f"close {old_record.close} -> {new_record.close}"
                    ),
                    event_time=new_record.event_time,
                    extra={
                        "old_close": old_record.close,
                        "new_close": new_record.close,
                    },
                )
            )
            logger.warning(
                "检测到数值修订（revised）：%s close %s -> %s",
                new_record.event_time.isoformat(),
                old_record.close,
                new_record.close,
            )
    return issues


def run_quality_checks(
    symbol: str,
    records: list[CryptoOhlcv1m],
    thresholds: QualityThresholds | None = None,
) -> QualitySummary:
    """对给定记录集合运行全部质量检查（不含隔离——隔离应在调用前先用
    validate_ohlc_integrity() 完成，传入本函数的应是已通过合法性校验的记录）。

    Args:
        symbol: 交易对代码。
        records: 待检查的记录（应已通过 validate_ohlc_integrity 的合法性校验）。
        thresholds: 阈值配置；为 None 时使用全局默认值（不按 symbol 区分）。
    """
    thresholds = thresholds or QualityThresholds()
    expected_interval = timedelta(minutes=thresholds.expected_interval_minutes)

    issues: list[QualityIssue] = []
    issues.extend(check_out_of_order(records))
    issues.extend(check_duplicates(records))

    sorted_records = sorted(records, key=lambda r: r.event_time)
    issues.extend(check_missing_bars(sorted_records, expected_interval))
    issues.extend(
        check_extreme_moves(sorted_records, thresholds.extreme_move_threshold)
    )
    issues.extend(
        check_volume_outliers(sorted_records, thresholds.volume_outlier_multiplier)
    )

    return QualitySummary(symbol=symbol, total_records=len(records), issues=issues)


def run_quality_checks_on_partition(
    storage, symbol: str, date_str: str, thresholds: QualityThresholds | None = None
) -> QualitySummary:
    """对指定 symbol + 日期的"整日 Clean 分区"运行质量检查，而不是只看本次
    新拉的批次——这样才能发现批次边界附近的跨批缺口（二节要求）。

    Args:
        storage: StorageLayer 实例，用于读取该分区的全部 Clean 记录。
        symbol: 交易对代码。
        date_str: UTC 日期字符串，如 "2026-12-01"。
        thresholds: 阈值配置。

    Returns:
        基于整日数据计算出的 QualitySummary。
    """
    from common.schema import AssetClass, QualityFlag as _QF  # 避免循环引用问题的局部导入保护

    df = storage.query_clean_ohlcv_partition(symbol, date_str).fetchdf()

    records = []
    for _, row in df.iterrows():
        # 存储层内部的时间列是不带时区的裸 UTC 值（见 common.schema.to_naive_utc），
        # 这里重建 CryptoOhlcv1m 记录时必须把 tzinfo=UTC 加回去，否则这里产生的
        # event_time 与调用方（如 apply_quality_flags 的 flagged_event_times 字典键）
        # 持有的带时区 event_time 不相等，会导致打标匹配不上。
        records.append(
            CryptoOhlcv1m(
                event_time=row["event_time"].to_pydatetime().replace(tzinfo=timezone.utc),
                exchange_time=row["exchange_time"].to_pydatetime().replace(tzinfo=timezone.utc),
                received_at=row["received_at"].to_pydatetime().replace(tzinfo=timezone.utc),
                available_at=row["available_at"].to_pydatetime().replace(tzinfo=timezone.utc),
                ingested_at=row["ingested_at"].to_pydatetime().replace(tzinfo=timezone.utc),
                asset_class=AssetClass(row["asset_class"]),
                symbol=row["symbol"],
                source=row["source"],
                open=row["open"], high=row["high"], low=row["low"], close=row["close"],
                volume=row["volume"], quote_volume=row["quote_volume"],
                trade_count=int(row["trade_count"]),
                quality_flag=_QF(row["quality_flag"]),
            )
        )

    return run_quality_checks(symbol, records, thresholds)


def apply_quality_flags(
    records: list[CryptoOhlcv1m], summary: QualitySummary
) -> list[CryptoOhlcv1m]:
    """根据质量检查结果，把存在问题的记录的 quality_flag 更新为对应标记。

    标记优先级（高到低，本次修复调整）：revised > duplicate_resolved >
    suspect_outlier（extreme_move/volume_outlier）> 原值。数值被修订
    （revised）现在排在重复去重（duplicate_resolved）之前——理由：一条记录
    "数值发生了变化"比它"曾经是重复记录"更需要下游注意，前者意味着这份
    数据的可信度本身存疑，后者只是存储层正常的去重结果。

    用显式的优先级数值比较（而不是依赖 summary.issues 列表的遍历顺序）来
    实现，确保无论 duplicate/revised 两类 issue 在列表里谁先谁后，最终结果
    都一致——这是本次修复前的一个隐藏风险点：旧实现用"只在当前标记不是
    duplicate_resolved 时才覆盖"的写法，结果依赖于遍历顺序是否恰好先处理
    了 duplicate。

    out_of_order 不改变 quality_flag（按二节约定，这类问题不打标到单条
    记录，只在摘要里计数），这里显式补全了 out_of_order 的处理路径（即
    "确认不打标"），避免这类问题被漏判成"未处理"。
    """
    # 优先级数值越大越优先；用这个映射做统一比较，避免顺序依赖。
    _PRIORITY = {
        QualityFlag.REVISED: 3,
        QualityFlag.DUPLICATE_RESOLVED: 2,
        QualityFlag.SUSPECT_OUTLIER: 1,
    }

    flagged_event_times: dict[datetime, QualityFlag] = {}

    def _maybe_upgrade(event_time: datetime, candidate_flag: QualityFlag) -> None:
        current = flagged_event_times.get(event_time)
        if current is None or _PRIORITY[candidate_flag] > _PRIORITY[current]:
            flagged_event_times[event_time] = candidate_flag

    for issue in summary.issues:
        if issue.event_time is None:
            continue
        if issue.issue_type == "duplicate":
            _maybe_upgrade(issue.event_time, QualityFlag.DUPLICATE_RESOLVED)
        elif issue.issue_type == "revised":
            _maybe_upgrade(issue.event_time, QualityFlag.REVISED)
        elif issue.issue_type in ("extreme_move", "volume_outlier"):
            _maybe_upgrade(issue.event_time, QualityFlag.SUSPECT_OUTLIER)
        elif issue.issue_type == "out_of_order":
            # 显式确认：out_of_order 不改变 quality_flag，只在摘要里计数。
            # 这个分支本身什么都不做，但存在的目的是让"out_of_order 被
            # 有意识地处理过"这件事在代码里可见，不是被遗漏的分支。
            continue
        elif issue.issue_type == "missing_gap":
            # missing_gap 是区间性问题，不对应单条记录，不在这里打标。
            continue

    result = []
    for r in records:
        new_flag = flagged_event_times.get(r.event_time, r.quality_flag)
        if new_flag != r.quality_flag:
            result.append(replace(r, quality_flag=new_flag))
        else:
            result.append(r)
    return result
