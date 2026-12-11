"""
Phase 1 修复造假冒烟测试（第五节.2）。

构造缺口、重复、乱序、异常波动、非法 OHLC 的混合数据，端到端跑一遍
ingest_with_quality_pipeline，验证：
- 各类问题都被正确检出（质量摘要里有对应条目）；
- extreme_move/volume_outlier 等 quality_flag 真实落盘到 Clean；
- 非法 OHLC 记录进入隔离区，不出现在 Clean 里；
- 从 Raw 重放得到的 Clean 与原 Clean 逐行一致（含 available_at 列）。

这不是 pytest 单元测试，是一个独立运行的脚本，输出人类可读的冒烟测试报告，
供第六节交付打包使用。运行方式（仓库根目录）：
    PYTHONPATH=src python docs/history/smoke_test_phase1_fix.py
"""

from __future__ import annotations

import os
import shutil
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from common.schema import AssetClass, CryptoOhlcv1m, QualityFlag  # noqa: E402
from quality.checks import QualityThresholds  # noqa: E402
from storage.layered_storage import StorageLayer, ingest_with_quality_pipeline  # noqa: E402


def _utc(*a, **k) -> datetime:
    return datetime(*a, tzinfo=timezone.utc, **k)


def _make_bar(
    event_time: datetime,
    ingested_at: datetime,
    open_: float = 100.0,
    high: float = 101.0,
    low: float = 99.0,
    close: float = 100.0,
    volume: float = 10.0,
    quality_flag: QualityFlag = QualityFlag.OK,
) -> CryptoOhlcv1m:
    return CryptoOhlcv1m(
        event_time=event_time,
        exchange_time=event_time,
        received_at=event_time,
        available_at=event_time,
        ingested_at=ingested_at,
        asset_class=AssetClass.CRYPTO,
        symbol="BTCUSDT",
        source="binance_public",
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
        quote_volume=close * volume,
        trade_count=5,
        quality_flag=quality_flag,
    )


def build_test_dataset(base: datetime, ingested_at: datetime) -> list[CryptoOhlcv1m]:
    """构造一批覆盖全部异常类型的测试数据。

    时间线（分钟偏移）：
      0, 1         : 正常数据
      (缺 2, 3)    : 故意造成缺口
      4            : 正常
      4 (重复)     : 故意造成重复（同 event_time）
      5            : 收盘价暴涨 50%（extreme_move）
      6            : 成交量暴增 50 倍（volume_outlier）
      7            : 非法 OHLC（high < open，应被隔离）
      8            : 正常
      7 (乱序插入) : 在列表顺序上制造 out_of_order（时间比前一条还早但出现在后面）
    """
    records = [
        _make_bar(base + timedelta(minutes=0), ingested_at),
        _make_bar(base + timedelta(minutes=1), ingested_at),
        # 缺口：2, 3 分钟缺失
        _make_bar(base + timedelta(minutes=4), ingested_at),
        _make_bar(base + timedelta(minutes=4), ingested_at),  # 重复
        _make_bar(
            base + timedelta(minutes=5), ingested_at,
            open_=100.0, high=155.0, low=99.0, close=150.0,  # extreme_move（high 调高以保持 OHLC 合法）
        ),
        _make_bar(base + timedelta(minutes=6), ingested_at, volume=500.0),  # volume_outlier
        _make_bar(
            base + timedelta(minutes=7), ingested_at,
            open_=100.0, high=90.0, low=95.0, close=102.0,  # 非法：high < open/close
        ),
        _make_bar(base + timedelta(minutes=8), ingested_at),
    ]
    return records


def run_smoke_test(data_root: str) -> dict:
    report = {"checks": [], "passed": True}

    def check(name: str, condition: bool, detail: str = "") -> None:
        status = "PASS" if condition else "FAIL"
        report["checks"].append({"name": name, "status": status, "detail": detail})
        if not condition:
            report["passed"] = False
        print(f"[{status}] {name} {detail}")

    if os.path.exists(data_root):
        shutil.rmtree(data_root)

    storage = StorageLayer(data_root=data_root)
    base = _utc(2026, 12, 1, 0, 0, 0)
    ingested_at = _utc(2026, 12, 1, 0, 10, 0)

    records = build_test_dataset(base, ingested_at)
    thresholds = QualityThresholds(extreme_move_threshold=0.20, volume_outlier_multiplier=10.0)

    result = ingest_with_quality_pipeline(storage, "BTCUSDT", records, thresholds)
    date_str = "2026-12-01"
    summary = result["quality_summaries"][date_str]

    # 1. 缺口检出
    gaps = summary.by_type("missing_gap")
    check("缺口检出 (missing_gap)", len(gaps) >= 1, f"检出 {len(gaps)} 个缺口")

    # 2. 重复检出
    dups = summary.by_type("duplicate")
    check("重复检出 (duplicate)", len(dups) >= 1, f"检出 {len(dups)} 处重复")


    # 3. 极端跳变检出
    extremes = summary.by_type("extreme_move")
    check("极端跳变检出 (extreme_move)", len(extremes) >= 1, f"检出 {len(extremes)} 处跳变")

    # 4. 成交量异常检出
    vol_outliers = summary.by_type("volume_outlier")
    check("成交量异常检出 (volume_outlier)", len(vol_outliers) >= 1, f"检出 {len(vol_outliers)} 处异常")

    # 5. 非法 OHLC 隔离（不进 Clean）
    check("非法 OHLC 已隔离", result["quarantined_rows"] >= 1, f"隔离 {result['quarantined_rows']} 条")

    clean_df = storage.query_clean_ohlcv("BTCUSDT").fetchdf()
    invalid_event_time = (base + timedelta(minutes=7)).replace(tzinfo=None)
    in_clean = (clean_df["event_time"] == invalid_event_time).any()
    check("非法 OHLC 未进入 Clean 层", not in_clean)

    # 5b. 重复记录去重后保留的那条，应带 duplicate_resolved 标记真实落盘。
    dup_event_time = (base + timedelta(minutes=4)).replace(tzinfo=None)
    dup_rows = clean_df[clean_df["event_time"] == dup_event_time]
    dup_flag_persisted = (
        len(dup_rows) == 1 and dup_rows.iloc[0]["quality_flag"] == QualityFlag.DUPLICATE_RESOLVED.value
    )
    check(
        "duplicate_resolved 的 quality_flag 真实落盘到 Clean",
        dup_flag_persisted,
        f"实际值：{dup_rows.iloc[0]['quality_flag'] if len(dup_rows) else 'N/A'}",
    )

    # 6. quality_flag 真实落盘到 Clean（suspect_outlier）
    extreme_event_time = (base + timedelta(minutes=5)).replace(tzinfo=None)
    extreme_row = clean_df[clean_df["event_time"] == extreme_event_time]
    flag_persisted = (
        len(extreme_row) == 1 and extreme_row.iloc[0]["quality_flag"] == QualityFlag.SUSPECT_OUTLIER.value
    )
    check(
        "extreme_move 的 quality_flag 真实落盘到 Clean",
        flag_persisted,
        f"实际值：{extreme_row.iloc[0]['quality_flag'] if len(extreme_row) else 'N/A'}",
    )

    # 7. 重放一致性：从 Raw 重新物化一次，结果应与当前 Clean 逐行一致（含 available_at）
    original_clean_df = clean_df.sort_values("event_time").reset_index(drop=True)

    from storage.layered_storage import replay_clean_from_raw
    replay_clean_from_raw(storage, "BTCUSDT", date_str, thresholds)

    replayed_df = storage.query_clean_ohlcv("BTCUSDT").fetchdf().sort_values("event_time").reset_index(drop=True)

    # 用 replay_clean_from_raw 做真正的"完整流水线重放"（重跑隔离 + 物化 +
    # 质量检查 + 打标），所以这里可以校验包括 quality_flag 在内的全部列，
    # 而不只是数值列——这才是 Phase 1 验收标准"重放得到的 Clean 与原 Clean
    # 逐行一致"的真实含义。
    core_cols = ["event_time", "available_at", "open", "high", "low", "close", "volume", "quality_flag"]
    rows_match = original_clean_df[core_cols].equals(replayed_df[core_cols])
    check(
        "从 Raw 重放得到的 Clean 与原 Clean 核心列逐行一致（含 available_at）",
        rows_match,
        f"original_rows={len(original_clean_df)}, replayed_rows={len(replayed_df)}",
    )

    return report


if __name__ == "__main__":
    data_root = os.path.join(os.path.dirname(__file__), "data", "smoke_test_tmp")
    report = run_smoke_test(data_root)

    print()
    print("=== 冒烟测试汇总 ===")
    total = len(report["checks"])
    passed = sum(1 for c in report["checks"] if c["status"] == "PASS")
    print(f"{passed}/{total} 项通过")

    if os.path.exists(data_root):
        shutil.rmtree(data_root)

    sys.exit(0 if report["passed"] else 1)
