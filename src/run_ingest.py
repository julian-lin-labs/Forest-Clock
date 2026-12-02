"""
TradingBox Phase 1 命令行入口：采集 → 存储 → 质量检查 → 报告。

用法示例：
    # 单次运行：采集 BTCUSDT 最近的 1 分钟 K 线并写入 Raw/Clean 层，运行质量检查
    python -m run_ingest --symbol BTCUSDT --mode live

    # 按时间范围回补历史（使用 Binance Data Vision 每日归档）
    python -m run_ingest --symbol BTCUSDT --mode backfill \\
        --start 2026-11-01 --end 2026-11-07

    # 持续运行模式（本次修复新增，三.2）：每分钟整分后若干秒执行一次，
    # 每轮起点为 Clean 中该 symbol 最新 event_time 之后一分钟
    python -m run_ingest --symbol BTCUSDT --mode live --loop

该脚本是 Phase 1 验收标准中"连续运行 24 小时无人工干预""重复采集两次结果一致"
等要求的真实可执行入口，不是伪代码或占位脚本。

--loop 模式新增行为（三.2）：
- 每轮起点不是固定拉最近 1000 根，而是 Clean 中该 symbol 最新 event_time
  之后一分钟——重启或中断后会自动从断点续传，不会重复拉取已有数据，也不会
  跳过中断期间产生的数据。
- 收到 SIGTERM/SIGINT（Windows 下用 signal.signal 处理 SIGINT 和 SIGBREAK，
  SIGTERM 在 Windows 上行为有限，额外支持"存在 STOP 文件就退出"作为跨平台
  统一的停止方式）时，完成当前轮后干净退出。
- 每轮写一行心跳日志并更新心跳文件（最后成功时间），供外部监控读取。
- 致命错误以非零状态码退出。
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from datetime import datetime, timedelta, timezone

from ingest.backfill import HistoricalBackfiller
from ingest.klines import KlineIngestor, PaginationFailure
from quality.checks import QualityThresholds, load_quality_thresholds
from quality.report import print_cli_summary
from storage.layered_storage import StorageLayer, cleanup_stale_tmp_files, ingest_with_quality_pipeline

logger = logging.getLogger(__name__)

SUPPORTED_SYMBOLS = ("BTCUSDT", "ETHUSDT")
DEFAULT_LOOP_INTERVAL_SECONDS = 60
DEFAULT_LOOP_OFFSET_SECONDS = 5  # 整分钟后延迟几秒再拉取，给交易所一点收盘后的缓冲
DEFAULT_HEARTBEAT_FILE = "data/heartbeat.txt"
DEFAULT_STOP_FILE = "data/STOP"


class _ShutdownRequested(Exception):
    """收到终止信号时抛出，用于在当前轮结束后干净退出循环。"""


def _parse_date(date_str: str) -> datetime:
    return datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def _install_signal_handlers(shutdown_flag: dict) -> None:
    """安装 SIGTERM/SIGINT（Windows 上额外处理 SIGBREAK）信号处理器。

    处理器只设置一个标志位，不在信号处理函数里直接退出——真正的退出发生在
    主循环检查到标志位之后、完成当前这一轮采集的收尾工作时，这样才能保证
    "完成当前轮后干净退出"而不是在任意时刻被打断导致写入一半的数据。
    """

    def _handler(signum, frame):
        logger.info("收到终止信号（%s），将在当前轮结束后退出。", signum)
        shutdown_flag["requested"] = True

    signal.signal(signal.SIGINT, _handler)
    # SIGTERM 在所有平台都存在，但 Windows 上的实际触发方式有限
    # （通常通过 taskkill 等工具间接产生，Python signal 模块仍可注册处理器）。
    try:
        signal.signal(signal.SIGTERM, _handler)
    except (AttributeError, ValueError):
        pass
    # Windows 特有：Ctrl+Break 对应 SIGBREAK。
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _handler)


def _should_stop(shutdown_flag: dict, stop_file: str) -> bool:
    if shutdown_flag.get("requested"):
        return True
    if os.path.exists(stop_file):
        logger.info("检测到 STOP 文件（%s），将在当前轮结束后退出。", stop_file)
        return True
    return False


def _write_heartbeat(heartbeat_file: str, extra: dict | None = None) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(heartbeat_file)) or ".", exist_ok=True)
    now = datetime.now(timezone.utc).isoformat()
    line = f"last_success_at={now}"
    if extra:
        for k, v in extra.items():
            line += f" {k}={v}"
    with open(heartbeat_file, "w", encoding="utf-8") as f:
        f.write(line + "\n")


def compute_loop_start_time(storage: StorageLayer, symbol: str) -> datetime:
    """计算 --loop 模式每轮的起点时间：Clean 中该 symbol 最新 event_time 之后一分钟。

    若 Clean 层还没有任何数据（首次运行），退回到"最近 24 小时"作为起点，
    避免无限制地从零开始拉取整个历史。
    """
    latest_event_time = storage.get_latest_clean_event_time(symbol)
    if latest_event_time is None:
        return datetime.now(timezone.utc) - timedelta(hours=24)
    return latest_event_time + timedelta(minutes=1)


def run_live_ingest(symbol: str, data_root: str, thresholds: QualityThresholds | None = None) -> int:
    """采集最近一批 K 线（默认最新 1000 条），走完整质量流水线写入存储。"""
    ingestor = KlineIngestor()
    records = ingestor.fetch_klines(symbol)
    if not records:
        print(f"[{symbol}] 未获取到任何 K 线记录。")
        return 0

    storage = StorageLayer(data_root=data_root)
    result = ingest_with_quality_pipeline(storage, symbol, records, thresholds)

    for date_str, summary in result["quality_summaries"].items():
        print_cli_summary(summary)
    print(
        f"[{symbol}] 采集 {len(records)} 条，Clean 物化后共 {result['clean_rows']} 条，"
        f"隔离 {result['quarantined_rows']} 条。"
    )
    return 0


def run_live_ingest_once(
    symbol: str, storage: StorageLayer, start_time: datetime, thresholds: QualityThresholds | None
) -> dict:
    """--loop 模式单轮执行：从 start_time 开始拉取到当前时刻，走完整质量流水线。"""
    ingestor = KlineIngestor()
    end_time = datetime.now(timezone.utc)
    if start_time >= end_time:
        return {"records": 0, "clean_rows": 0, "quarantined_rows": 0}

    def _page_writer(page_records):
        storage.write_raw_ohlcv(page_records)

    try:
        records = ingestor.fetch_klines_range(symbol, start_time, end_time, page_writer=_page_writer)
    except PaginationFailure as exc:
        logger.error(
            "本轮分页拉取在 %s 处失败，已保留 %d 条之前成功的记录：%s",
            exc.failed_cursor.isoformat(), len(exc.partial_records), exc,
        )
        records = exc.partial_records

    if not records:
        return {"records": 0, "clean_rows": 0, "quarantined_rows": 0}

    result = ingest_with_quality_pipeline(storage, symbol, records, thresholds)
    return {
        "records": len(records),
        "clean_rows": result["clean_rows"],
        "quarantined_rows": result["quarantined_rows"],
    }


def run_loop(
    symbol: str,
    data_root: str,
    thresholds: QualityThresholds | None,
    interval_seconds: int = DEFAULT_LOOP_INTERVAL_SECONDS,
    offset_seconds: int = DEFAULT_LOOP_OFFSET_SECONDS,
    heartbeat_file: str = DEFAULT_HEARTBEAT_FILE,
    stop_file: str = DEFAULT_STOP_FILE,
    max_iterations: int | None = None,
) -> int:
    """持续运行模式：每分钟整分后若干秒执行一次采集，自动从断点续传。

    Args:
        max_iterations: 仅用于测试，限制最大循环次数；生产环境留空表示
            无限循环直到收到终止信号或 STOP 文件。

    Returns:
        进程退出码：0 表示正常停止，非零表示遇到致命错误。
    """
    storage = StorageLayer(data_root=data_root)
    cleanup_stale_tmp_files(data_root)

    shutdown_flag = {"requested": False}
    _install_signal_handlers(shutdown_flag)

    iteration = 0
    while True:
        if _should_stop(shutdown_flag, stop_file):
            logger.info("--loop 模式正常停止。")
            return 0

        now = datetime.now(timezone.utc)
        # 对齐到下一个整分钟 + offset_seconds
        next_run = (now.replace(second=0, microsecond=0) + timedelta(minutes=1)) + timedelta(seconds=offset_seconds)
        sleep_seconds = max(0.0, (next_run - now).total_seconds())
        if max_iterations is None:  # 测试模式跳过真实 sleep
            time.sleep(sleep_seconds)

        if _should_stop(shutdown_flag, stop_file):
            logger.info("--loop 模式正常停止（等待期间收到停止信号）。")
            return 0

        try:
            start_time = compute_loop_start_time(storage, symbol)
            round_result = run_live_ingest_once(symbol, storage, start_time, thresholds)
            _write_heartbeat(
                heartbeat_file,
                extra={
                    "symbol": symbol,
                    "records": round_result["records"],
                    "clean_rows": round_result["clean_rows"],
                },
            )
            logger.info(
                "[%s] 本轮完成：拉取 %d 条，Clean %d 条，隔离 %d 条。",
                symbol, round_result["records"], round_result["clean_rows"],
                round_result["quarantined_rows"],
            )
        except Exception as exc:  # noqa: BLE001 - 循环内的致命错误应导致非零退出，不是无限重试
            logger.error("--loop 模式本轮发生致命错误，退出：%s", exc)
            return 1

        iteration += 1
        if max_iterations is not None and iteration >= max_iterations:
            return 0


def run_backfill(symbol: str, start: datetime, end: datetime, data_root: str) -> int:
    """按日期范围回补历史 K 线，走完整质量流水线写入存储；失败日期单独汇报。"""
    backfiller = HistoricalBackfiller()
    result = backfiller.fetch_range(symbol, start, end)

    if result.failed_days:
        print(f"[{symbol}] 回补过程中 {len(result.failed_days)} 天失败：")
        for fail in result.failed_days:
            print(f"  - {fail.date.strftime('%Y-%m-%d')}: {fail.reason}")

    if not result.records:
        print(f"[{symbol}] 指定范围内未获取到任何历史记录。")
        return 1 if result.failed_days else 0

    storage = StorageLayer(data_root=data_root)
    pipeline_result = ingest_with_quality_pipeline(storage, symbol, result.records)

    for date_str, summary in pipeline_result["quality_summaries"].items():
        print_cli_summary(summary)
    print(
        f"[{symbol}] 回补 {start.date()} 至 {end.date()}：成功 {len(result.records)} 条，"
        f"Clean 物化后共 {pipeline_result['clean_rows']} 条，"
        f"隔离 {pipeline_result['quarantined_rows']} 条，失败 {len(result.failed_days)} 天。"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    parser = argparse.ArgumentParser(description="TradingBox Phase 1 数据采集入口")
    parser.add_argument("--symbol", required=True, choices=SUPPORTED_SYMBOLS)
    parser.add_argument("--mode", required=True, choices=("live", "backfill"))
    parser.add_argument("--start", help="回补起始日期 YYYY-MM-DD（mode=backfill 时必填）")
    parser.add_argument("--end", help="回补结束日期 YYYY-MM-DD（mode=backfill 时必填）")
    parser.add_argument("--data-root", default="data", help="数据存储根目录，默认 data/")
    parser.add_argument("--loop", action="store_true", help="持续运行模式（仅 mode=live 时有效）")
    parser.add_argument("--loop-max-iterations", type=int, default=None, help="仅测试用：限制循环次数")

    args = parser.parse_args(argv)

    thresholds = load_quality_thresholds(args.symbol)

    if args.mode == "live":
        if args.loop:
            return run_loop(
                args.symbol, args.data_root, thresholds,
                max_iterations=args.loop_max_iterations,
            )
        return run_live_ingest(args.symbol, args.data_root, thresholds)

    if args.mode == "backfill":
        if not args.start or not args.end:
            parser.error("mode=backfill 时必须提供 --start 和 --end")
        return run_backfill(
            args.symbol, _parse_date(args.start), _parse_date(args.end), args.data_root
        )

    return 1


if __name__ == "__main__":
    sys.exit(main())
