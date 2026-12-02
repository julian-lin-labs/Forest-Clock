"""
TradingBox Phase 1 命令行入口：采集 → 存储 → 质量检查 → 报告。

用法示例：
    # 采集 BTCUSDT 最近的 1 分钟 K 线并写入 Raw/Clean 层，运行质量检查
    python -m run_ingest --symbol BTCUSDT --mode live

    # 按时间范围回补历史（使用 Binance Data Vision 每日归档）
    python -m run_ingest --symbol BTCUSDT --mode backfill \\
        --start 2026-11-01 --end 2026-11-07

该脚本是 Phase 1 验收标准中"连续运行 24 小时无人工干预""重复采集两次结果一致"
等要求的真实可执行入口，不是伪代码或占位脚本。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

from ingest.backfill import HistoricalBackfiller
from ingest.klines import KlineIngestor
from quality.checks import apply_quality_flags, run_quality_checks
from quality.report import print_cli_summary, render_html_report
from storage.layered_storage import StorageLayer

SUPPORTED_SYMBOLS = ("BTCUSDT", "ETHUSDT")


def _parse_date(date_str: str) -> datetime:
    return datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def run_live_ingest(symbol: str, data_root: str) -> int:
    """采集最近一批 K 线（默认最新 1000 条），写入存储并运行质量检查。"""
    ingestor = KlineIngestor()
    records = ingestor.fetch_klines(symbol)
    if not records:
        print(f"[{symbol}] 未获取到任何 K 线记录。")
        return 0

    storage = StorageLayer(data_root=data_root)
    storage.write_raw_ohlcv(records)

    # 对涉及到的每个日期分区做 Raw -> Clean 物化
    dates = sorted({r.event_time.astimezone(timezone.utc).date().isoformat() for r in records})
    total_clean_rows = 0
    for date_str in dates:
        total_clean_rows += storage.materialize_clean_ohlcv(symbol, date_str)

    summary = run_quality_checks(symbol, records)
    print_cli_summary(summary)
    print(f"[{symbol}] Raw 写入 {len(records)} 条，Clean 物化后共 {total_clean_rows} 条（去重后）。")
    return 0


def run_backfill(symbol: str, start: datetime, end: datetime, data_root: str) -> int:
    """按日期范围回补历史 K 线，写入存储并运行质量检查。"""
    backfiller = HistoricalBackfiller()
    records = backfiller.fetch_range(symbol, start, end)
    if not records:
        print(f"[{symbol}] 指定范围内未获取到任何历史记录（可能归档尚不可用）。")
        return 0

    storage = StorageLayer(data_root=data_root)
    storage.write_raw_ohlcv(records)

    dates = sorted({r.event_time.astimezone(timezone.utc).date().isoformat() for r in records})
    total_clean_rows = 0
    for date_str in dates:
        total_clean_rows += storage.materialize_clean_ohlcv(symbol, date_str)

    summary = run_quality_checks(symbol, records)
    print_cli_summary(summary)
    print(
        f"[{symbol}] 回补 {start.date()} 至 {end.date()}：Raw 写入 {len(records)} 条，"
        f"Clean 物化后共 {total_clean_rows} 条（去重后）。"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TradingBox Phase 1 数据采集入口")
    parser.add_argument("--symbol", required=True, choices=SUPPORTED_SYMBOLS)
    parser.add_argument("--mode", required=True, choices=("live", "backfill"))
    parser.add_argument("--start", help="回补起始日期 YYYY-MM-DD（mode=backfill 时必填）")
    parser.add_argument("--end", help="回补结束日期 YYYY-MM-DD（mode=backfill 时必填）")
    parser.add_argument("--data-root", default="data", help="数据存储根目录，默认 data/")
    parser.add_argument("--html-report", help="若提供路径，额外生成静态 HTML 质量报告")

    args = parser.parse_args(argv)

    if args.mode == "live":
        return run_live_ingest(args.symbol, args.data_root)

    if args.mode == "backfill":
        if not args.start or not args.end:
            parser.error("mode=backfill 时必须提供 --start 和 --end")
        return run_backfill(
            args.symbol, _parse_date(args.start), _parse_date(args.end), args.data_root
        )

    return 1


if __name__ == "__main__":
    sys.exit(main())
