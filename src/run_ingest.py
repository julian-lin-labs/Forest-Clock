"""
Forest Clock Phase 1 命令行入口：采集 → 存储 → 质量检查 → 报告。

用法示例：
    # 单次运行：采集 BTCUSDT 最近的 1 分钟 K 线并写入 Raw/Clean 层，运行质量检查
    python -m run_ingest --symbol BTCUSDT --mode live

    # 按时间范围回补历史（使用 Binance Data Vision 每日归档）
    python -m run_ingest --symbol BTCUSDT --mode backfill \\
        --start 2026-11-01 --end 2026-11-07

    # 持续运行模式：每分钟整分后若干秒执行一次
    python -m run_ingest --symbol BTCUSDT --mode live --loop

    # 同时运行 BTCUSDT 和 ETHUSDT（一个交易对一个进程，见 README「同时运行多个交易对」节）：
    python -m run_ingest --symbol BTCUSDT --mode live --loop --data-root data &
    python -m run_ingest --symbol ETHUSDT --mode live --loop --data-root data &
    # 心跳文件默认按交易对区分（<data_root>/heartbeat_BTCUSDT.txt、
    # <data_root>/heartbeat_ETHUSDT.txt），STOP 文件默认两个交易对共用
    # （<data_root>/STOP，存在即两个进程都会在当前轮结束后退出），
    # 两者都可以用 --heartbeat-file / --stop-file 覆盖。

该脚本是 Phase 1 验收标准中"连续运行 24 小时无人工干预""重复采集两次结果一致"
等要求的真实可执行入口，不是伪代码或占位脚本。

--loop 模式退出码约定（本次修复新增，对应 docs/quality_spec.md 的「--loop 错误
处理与退出码」一节）：
    0   正常停止（收到终止信号或 STOP 文件）。
    1   其他意外异常（程序错误），与下面两种区分开，便于运维快速判断是
        "代码本身出了问题" 还是 "环境/限频" 问题。
    2   连续多轮暂时性网络错误达到上限（EXIT_CODE_PERSISTENT_NETWORK_FAILURE）。
    3   触发 418（IP 被封），立即退出（EXIT_CODE_IP_BANNED）。

三类错误处理：
- 暂时性网络错误（重试耗尽的超时、连接失败、5xx、429）：本轮记日志并跳过，
  下一分钟继续——下一轮起点本来就是 Clean 中最新 event_time 之后一分钟，
  会自动补齐这一轮没拉到的数据。连续失败达到上限
  （DEFAULT_MAX_CONSECUTIVE_NETWORK_FAILURES，默认 30 轮）才以退出码 2 退出。
- 418（IP 被封）：以退出码 3 立即退出，日志写清原因和建议等待时间，不再
  继续尝试（由 BinancePublicClient 的 IpBannedError 触发）。
- 其他意外异常（程序错误，如代码逻辑 bug）：以退出码 1 退出。

每轮心跳日志记录本轮重试次数和是否发生网络错误，用于事后统计
（见 _write_heartbeat 的 extra 字段）。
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
from ingest.binance_client import BinancePublicAPIError, IpBannedError
from ingest.klines import KlineIngestor, PaginationFailure
from ingest.derivatives import DerivativesIngestor
from quality.checks import QualityThresholds, load_quality_thresholds
from quality.report import print_cli_summary
from storage.layered_storage import StorageLayer, cleanup_stale_tmp_files, ingest_with_quality_pipeline

# 统一时间源：所有"当前时间"取值走 common.schema.utcnow（可被测试注入），
# 不直接调用 datetime.now(timezone.utc)。这样时间相关逻辑（如 --loop 续传
# 起点、心跳时间）在测试中可被可控地模拟，避免真实系统时间污染。
from common.schema import utcnow

logger = logging.getLogger(__name__)

SUPPORTED_SYMBOLS = ("BTCUSDT", "ETHUSDT")
DEFAULT_LOOP_INTERVAL_SECONDS = 60
DEFAULT_LOOP_OFFSET_SECONDS = 5  # 整分钟后延迟几秒再拉取，给交易所一点收盘后的缓冲
DEFAULT_STOP_FILE_NAME = "STOP"  # 两个交易对共用，相对 data_root
DEFAULT_MAX_CONSECUTIVE_NETWORK_FAILURES = 30

# 退出码常量（三.1 要求的三分类）。
EXIT_CODE_OK = 0
EXIT_CODE_PROGRAM_ERROR = 1
EXIT_CODE_PERSISTENT_NETWORK_FAILURE = 2
EXIT_CODE_IP_BANNED = 3


def _parse_date(date_str: str) -> datetime:
    return datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def default_heartbeat_file(data_root: str, symbol: str) -> str:
    """心跳文件默认路径：<data_root>/heartbeat_<SYMBOL>.txt（按交易对区分，
    这样多个交易对各自一个进程时心跳文件不会互相覆盖）。"""
    return os.path.join(data_root, f"heartbeat_{symbol}.txt")


def default_stop_file(data_root: str) -> str:
    """STOP 文件默认路径：<data_root>/STOP（两个交易对共用同一个 data_root 时
    会共用这一个文件——存在即表示"所有读这个 data_root 的 --loop 进程都应该
    在当前轮结束后退出"）。"""
    return os.path.join(data_root, DEFAULT_STOP_FILE_NAME)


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
    try:
        signal.signal(signal.SIGTERM, _handler)
    except (AttributeError, ValueError):
        pass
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
    now = utcnow().isoformat()
    line = f"last_success_at={now}"
    if extra:
        for k, v in extra.items():
            line += f" {k}={v}"
    with open(heartbeat_file, "w", encoding="utf-8") as f:
        f.write(line + "\n")


def compute_loop_start_time(storage: StorageLayer, symbol: str) -> datetime:
    """计算 --loop 模式每轮的起点时间：Clean 中该 symbol 最新 event_time 对应
    K 线之后那一根的开盘时间。

    若 Clean 层还没有任何数据（首次运行），退回到"最近 24 小时"作为起点，
    避免无限制地从零开始拉取整个历史。

    本次修复：原实现用 `latest_event_time + timedelta(minutes=1)` 作为起点，
    但 event_time 存的是 K 线的收盘时间（close_time），下一根 K 线的开盘
    时间应为 `close_time + 1毫秒`，不是 `+1分钟`——用 `+1分钟` 算出的时间点
    比下一根真实的开盘时间晚了近 60 秒，作为 Binance API 的 startTime
    传入后会把"下一根"本身排除在外，正是 24 小时运行实测报告中"奇数分钟
    系统性丢失、约 50%"的根因（详见 src/ingest/klines.py 的
    fetch_klines_range 文档字符串）。
    """
    latest_event_time = storage.get_latest_clean_event_time(symbol)
    if latest_event_time is None:
        return utcnow() - timedelta(hours=24)
    return latest_event_time + timedelta(milliseconds=1)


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


class _RoundOutcome:
    """单轮采集的结果分类：成功 / 暂时性网络错误 / 致命错误。"""

    def __init__(self, kind: str, retry_count: int = 0, detail: str = ""):
        self.kind = kind  # "success" | "network_error" | "ip_banned" | "program_error"
        self.retry_count = retry_count
        self.detail = detail


def run_live_ingest_once(
    symbol: str, storage: StorageLayer, start_time: datetime, thresholds: QualityThresholds | None
) -> tuple[dict, _RoundOutcome]:
    """--loop 模式单轮执行：从 start_time 开始拉取到当前时刻，走完整质量流水线。

    返回 (结果字典, 本轮分类结果)。三类结果对应三.1 的错误处理分类：
    - 暂时性网络错误（PaginationFailure.original_error 是
      BinancePublicAPIError/RateLimitExceeded/InvalidResponseError 等网络类
      异常，即重试耗尽的超时/连接失败/5xx/429/响应无效）：不向上抛异常，
      返回已成功拉到的部分数据，分类为 "network_error"，由调用方（run_loop）
      决定是否累计到连续失败计数。
    - 418（PaginationFailure.original_error 是 IpBannedError，或者异常本身
      就是 IpBannedError）：向上抛出 IpBannedError，由 run_loop 捕获并立即退出。
    - 其他异常（PaginationFailure.original_error 是未分类的异常，如代码
      逻辑错误）：向上抛出，由 run_loop 归类为 "program_error"。

    关键点：fetch_klines_range() 内部对分页失败统一包装成
    PaginationFailure（见 src/ingest/klines.py），不管根因是 418、普通网络
    错误还是未分类异常，都会先变成 PaginationFailure——所以本函数必须解包
    exc.original_error 按真实根因分流，不能只看 PaginationFailure 这个外层
    类型就统一当"网络错误"处理（这是本次修复前的一个真实 bug：418 被分页
    包装后，本来该走"立即退出"的路径，结果被误判成了"暂时性网络错误，
    跳过本轮继续"）。
    """
    ingestor = KlineIngestor()
    end_time = utcnow()
    if start_time >= end_time:
        return {"records": 0, "clean_rows": 0, "quarantined_rows": 0}, _RoundOutcome("success")

    def _page_writer(page_records):
        storage.write_raw_ohlcv(page_records)

    try:
        records = ingestor.fetch_klines_range(symbol, start_time, end_time, page_writer=_page_writer)
    except IpBannedError:
        # fetch_klines_range 如果有一天改成不再统一包装、直接让 418 冒泡，
        # 这里兜底处理，保证行为一致。
        raise
    except PaginationFailure as exc:
        # 必须按 original_error 的真实类型分流，不能把 PaginationFailure
        # 这个外层包装类型直接当成"网络错误"。
        if isinstance(exc.original_error, IpBannedError):
            logger.error(
                "本轮分页拉取在 %s 处失败，根因是 418（IP 被封），立即向上抛出：%s",
                exc.failed_cursor.isoformat(), exc.original_error,
            )
            raise exc.original_error

        if not isinstance(exc.original_error, BinancePublicAPIError):
            # original_error 不是已知的网络类异常（BinancePublicAPIError 及其
            # 子类，IpBannedError 已经在上面单独处理），视为未分类的程序错误，
            # 向上抛出让 run_loop 归类为 program_error，而不是误判成网络错误。
            logger.error(
                "本轮分页拉取在 %s 处失败，根因不是已知的网络类异常，"
                "视为程序错误向上抛出：%s",
                exc.failed_cursor.isoformat(), exc.original_error,
            )
            raise exc.original_error

        # 根因确认是网络类异常（BinancePublicAPIError 及其子类，排除
        # IpBannedError），按暂时性网络错误处理：本轮跳过，已成功拉到的
        # 部分数据仍然保留使用，不向上抛异常。
        logger.warning(
            "本轮分页拉取在 %s 处失败（暂时性网络错误），已保留 %d 条之前成功的记录，"
            "本轮跳过剩余部分，下一轮会从断点自动续传：%s",
            exc.failed_cursor.isoformat(), len(exc.partial_records), exc,
        )
        records = exc.partial_records
        if not records:
            return {"records": 0, "clean_rows": 0, "quarantined_rows": 0}, _RoundOutcome(
                "network_error", detail=str(exc)
            )
        result = ingest_with_quality_pipeline(storage, symbol, records, thresholds)
        return {
            "records": len(records),
            "clean_rows": result["clean_rows"],
            "quarantined_rows": result["quarantined_rows"],
        }, _RoundOutcome("network_error", detail=str(exc))

    if not records:
        return {"records": 0, "clean_rows": 0, "quarantined_rows": 0}, _RoundOutcome("success")

    result = ingest_with_quality_pipeline(storage, symbol, records, thresholds)
    return {
        "records": len(records),
        "clean_rows": result["clean_rows"],
        "quarantined_rows": result["quarantined_rows"],
    }, _RoundOutcome("success")


def run_loop(
    symbol: str,
    data_root: str,
    thresholds: QualityThresholds | None,
    interval_seconds: int = DEFAULT_LOOP_INTERVAL_SECONDS,
    offset_seconds: int = DEFAULT_LOOP_OFFSET_SECONDS,
    heartbeat_file: str | None = None,
    stop_file: str | None = None,
    max_iterations: int | None = None,
    max_consecutive_network_failures: int = DEFAULT_MAX_CONSECUTIVE_NETWORK_FAILURES,
) -> int:
    """持续运行模式：每分钟整分后若干秒执行一次采集，自动从断点续传。

    Args:
        max_iterations: 仅用于测试，限制最大循环次数；生产环境留空表示
            无限循环直到收到终止信号或 STOP 文件。
        max_consecutive_network_failures: 连续暂时性网络错误达到此上限后，
            以 EXIT_CODE_PERSISTENT_NETWORK_FAILURE 退出（三.1 要求）。

    Returns:
        进程退出码：见模块文档字符串的退出码约定。
    """
    heartbeat_file = heartbeat_file or default_heartbeat_file(data_root, symbol)
    stop_file = stop_file or default_stop_file(data_root)

    storage = StorageLayer(data_root=data_root)
    cleanup_stale_tmp_files(data_root)

    shutdown_flag = {"requested": False}
    _install_signal_handlers(shutdown_flag)

    iteration = 0
    consecutive_network_failures = 0

    while True:
        if _should_stop(shutdown_flag, stop_file):
            logger.info("[%s] --loop 模式正常停止。", symbol)
            return EXIT_CODE_OK

        now = utcnow()
        next_run = (now.replace(second=0, microsecond=0) + timedelta(minutes=1)) + timedelta(seconds=offset_seconds)
        sleep_seconds = max(0.0, (next_run - now).total_seconds())
        if max_iterations is None:  # 测试模式跳过真实 sleep
            time.sleep(sleep_seconds)

        if _should_stop(shutdown_flag, stop_file):
            logger.info("[%s] --loop 模式正常停止（等待期间收到停止信号）。", symbol)
            return EXIT_CODE_OK

        try:
            start_time = compute_loop_start_time(storage, symbol)
            round_result, outcome = run_live_ingest_once(symbol, storage, start_time, thresholds)

            had_network_error = outcome.kind == "network_error"
            if had_network_error:
                consecutive_network_failures += 1
            else:
                consecutive_network_failures = 0

            _write_heartbeat(
                heartbeat_file,
                extra={
                    "symbol": symbol,
                    "records": round_result["records"],
                    "clean_rows": round_result["clean_rows"],
                    "network_error_this_round": had_network_error,
                    "consecutive_network_failures": consecutive_network_failures,
                },
            )
            logger.info(
                "[%s] 本轮完成：拉取 %d 条，Clean %d 条，隔离 %d 条，本轮网络错误=%s，"
                "连续网络错误轮数=%d。",
                symbol, round_result["records"], round_result["clean_rows"],
                round_result["quarantined_rows"], had_network_error, consecutive_network_failures,
            )

            if consecutive_network_failures >= max_consecutive_network_failures:
                logger.error(
                    "[%s] 连续 %d 轮发生暂时性网络错误，达到上限 %d，以持续失败退出码退出。",
                    symbol, consecutive_network_failures, max_consecutive_network_failures,
                )
                return EXIT_CODE_PERSISTENT_NETWORK_FAILURE

        except IpBannedError as exc:
            logger.error(
                "[%s] 触发 418（IP 被封），立即退出。原因：%s，建议等待秒数：%s",
                symbol, exc, getattr(exc, "retry_after_seconds", "未知"),
            )
            return EXIT_CODE_IP_BANNED
        except Exception as exc:  # noqa: BLE001 - 其他未分类的意外异常视为程序错误
            logger.error("[%s] --loop 模式本轮发生未分类的致命错误，退出：%s", symbol, exc)
            return EXIT_CODE_PROGRAM_ERROR

        iteration += 1
        if max_iterations is not None and iteration >= max_iterations:
            return EXIT_CODE_OK


def run_derivatives(symbol: str, start: datetime, end: datetime, data_root: str) -> int:
    """采集/回补指定区间的资金费率并写入 Raw 层（crypto_derivatives）。"""
    # end 传入的是当日 00:00，扩到当日 23:59:59，让单日区间也能覆盖当天 8h 结算点
    end_inclusive = end + timedelta(days=1) - timedelta(milliseconds=1)
    ingestor = DerivativesIngestor()
    records = ingestor.fetch_funding_rate_range(symbol, start, end_inclusive)
    if not records:
        print(f"[{symbol}] {start.date()} ~ {end.date()} 未获取到资金费率记录。")
        return 1
    storage = StorageLayer(data_root=data_root)
    path = storage.write_raw_derivatives(records)
    print(
        f"[{symbol}] 资金费率 {start.date()} ~ {end.date()}："
        f"采集 {len(records)} 条（每 8h 一条），写入 Raw 层：{path}"
    )
    return 0


def run_backfill(symbol: str, start: datetime, end: datetime, data_root: str,
                 thresholds: QualityThresholds | None = None) -> int:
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
    # 传入 per-symbol 质量阈值，使回补分区打标口径与 live/重放一致（此前不传→按默认 10×/20%）
    pipeline_result = ingest_with_quality_pipeline(storage, symbol, result.records, thresholds)

    for date_str, summary in pipeline_result["quality_summaries"].items():
        print_cli_summary(summary)
    print(
        f"[{symbol}] 回补 {start.date()} 至 {end.date()}：成功 {len(result.records)} 条，"
        f"Clean 物化后共 {pipeline_result['clean_rows']} 条，"
        f"隔离 {pipeline_result['quarantined_rows']} 条，失败 {len(result.failed_days)} 天。"
    )
    # 打回项 2：有失败日期时退出码为 1（不再因 records 非空就掩盖失败）
    return 1 if result.failed_days else 0


def run_sample(symbol: str, data_root: str, thresholds: QualityThresholds | None = None,
               days: int = 7) -> int:
    """一键短区间回补（子项 4 最小样本数据）：回补最近 days 天（默认 7 天）历史 K 线 + 资金费率。

    为阶段 2 总验收「全新环境约 10 分钟采 7 天 BTC/ETH K线+资金费」提供一键入口。
    复用 run_backfill（K线）与 run_derivatives（资金费率），不新增业务逻辑。

    日期口径（打回项 2）：以昨日（UTC）为最后一个完整日，区间恰好 days 个日历日，
    不含今日——今日每日归档尚不存在，纳入必然产生一个 failed_day 且掩盖真实失败。
    失败传递：任一阶段 failed_days>0 时退出码为 1（覆盖 run_backfill 有记录仍回 0 的缺口）。
    """
    today = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    end = today - timedelta(days=1)          # 最后一个完整日：昨日
    start = end - timedelta(days=max(1, days) - 1)   # 含首尾恰好 days 个日历日
    print(f"[{symbol}] 一键短区间回补：最近 {days} 个完整日（{start.date()} ~ {end.date()}，不含今日）")
    rc = run_backfill(symbol, start, end, data_root, thresholds)
    rc2 = run_derivatives(symbol, start, end, data_root)
    # 失败传递：任一阶段非 0 即整体非 0（成功为 0，失败取第一个非 0 的值）
    return rc if rc else rc2


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    parser = argparse.ArgumentParser(description="Forest Clock Phase 1 数据采集入口")
    parser.add_argument("--symbol", required=True, choices=SUPPORTED_SYMBOLS)
    parser.add_argument("--mode", required=True, choices=("live", "backfill", "derivatives", "sample"))
    parser.add_argument("--start", help="回补起始日期 YYYY-MM-DD（mode=backfill 时必填）")
    parser.add_argument("--end", help="回补结束日期 YYYY-MM-DD（mode=backfill 时必填）")
    parser.add_argument("--sample-days", type=int, default=7, help="mode=sample 时回补最近 N 天，默认 7")
    parser.add_argument("--data-root", default="data", help="数据存储根目录，默认 data/")
    parser.add_argument("--loop", action="store_true", help="持续运行模式（仅 mode=live 时有效）")
    parser.add_argument("--loop-max-iterations", type=int, default=None, help="仅测试用：限制循环次数")
    parser.add_argument(
        "--heartbeat-file", default=None,
        help="心跳文件路径，默认 <data-root>/heartbeat_<SYMBOL>.txt",
    )
    parser.add_argument(
        "--stop-file", default=None,
        help="STOP 文件路径，默认 <data-root>/STOP（多个交易对共用同一 data-root 时共用此文件）",
    )
    parser.add_argument(
        "--max-consecutive-network-failures", type=int, default=DEFAULT_MAX_CONSECUTIVE_NETWORK_FAILURES,
        help="连续暂时性网络错误达到此轮数后以持续失败退出码退出",
    )

    args = parser.parse_args(argv)

    thresholds = load_quality_thresholds(args.symbol)

    if args.mode == "live":
        if args.loop:
            return run_loop(
                args.symbol, args.data_root, thresholds,
                heartbeat_file=args.heartbeat_file,
                stop_file=args.stop_file,
                max_iterations=args.loop_max_iterations,
                max_consecutive_network_failures=args.max_consecutive_network_failures,
            )
        return run_live_ingest(args.symbol, args.data_root, thresholds)

    if args.mode == "backfill":
        if not args.start or not args.end:
            parser.error("mode=backfill 时必须提供 --start 和 --end")
        return run_backfill(
            args.symbol, _parse_date(args.start), _parse_date(args.end), args.data_root, thresholds
        )

    if args.mode == "sample":
        return run_sample(args.symbol, args.data_root, thresholds, days=args.sample_days)

    if args.mode == "derivatives":
        if not args.start or not args.end:
            parser.error("mode=derivatives 时必须提供 --start 和 --end")
        return run_derivatives(
            args.symbol, _parse_date(args.start), _parse_date(args.end), args.data_root
        )

    return 1


if __name__ == "__main__":
    sys.exit(main())
