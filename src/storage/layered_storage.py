"""
分层存储层：Raw → Clean，Parquet 文件按资产与日期分区，DuckDB 作为统一查询入口。

对应基线 Phase 1 交付物 3：
    "Raw 层（原始）→ Clean 层（清洗）分层，Parquet 文件按资产和日期分区，
     DuckDB 作为统一查询入口。"

目录布局（相对 data_root，默认 data/）：
    data/
      raw/
        crypto_ohlcv_1m/
          symbol=BTCUSDT/date=2026-12-01/part-<ingested_at_epoch_ms>.parquet
      clean/
        crypto_ohlcv_1m/
          symbol=BTCUSDT/date=2026-12-01/part.parquet   # 去重/排序后的唯一文件
      quarantine/
        crypto_ohlcv_1m/
          symbol=BTCUSDT/date=2026-12-01/part.parquet   # 非法 OHLC 隔离区

本次修复（Phase 1 fix review）新增：
- 一.1：available_at 不得因重复采集而变化。去重键 (symbol, event_time) 不变，
  数值字段取 ingested_at 最新的一条，但 available_at 取该键所有记录中
  "最早的非回补记录"的值；只有回补记录时才用回补记录的值。同一键多次
  采集数值不一致时，quality_flag 记为 revised，不静默覆盖。
- 二：执行顺序改为"采集 → 原始数据原样写入 Raw（不修改，作为证据）→
  对该日去重后的整日分区运行质量检查 → 打标 → 写入 Clean"；非法 OHLC
  记录写入 data/quarantine/ 对应分区，不进入 Clean。
- 三.4：写入原子性——先写 .tmp 再 os.replace；Windows 上目标文件被占用时
  做有限次重试，仍失败则记录并保留 .tmp，不留半截 .parquet，不吞异常。
- 三.5：symbol/date 参数做白名单/正则校验；DuckDB SQL 路径统一用正斜杠。
"""

from __future__ import annotations

import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from common.schema import CryptoDerivative, CryptoOhlcv1m, QualityFlag, to_naive_utc

logger = logging.getLogger(__name__)

DEFAULT_DATA_ROOT = "data"

# symbol 白名单：全大写字母+数字，2-20 个字符（覆盖 BTCUSDT 等交易对命名）。
_SYMBOL_PATTERN = re.compile(r"^[A-Z0-9]{2,20}$")
# date 白名单：严格的 YYYY-MM-DD 格式。
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Windows 上目标文件被占用时 os.replace 可能抛 PermissionError，重试次数与间隔。
_ATOMIC_REPLACE_MAX_RETRIES = 5
_ATOMIC_REPLACE_RETRY_DELAY_SECONDS = 0.2


def validate_symbol(symbol: str) -> bool:
    """校验 symbol 是否符合白名单（全大写字母+数字，2-20 字符）。

    用于防止 symbol 被用来做路径穿越或拼入 SQL 导致注入（三.5 要求）。
    """
    return bool(_SYMBOL_PATTERN.match(symbol))


def validate_date_str(date_str: str) -> bool:
    """校验日期字符串是否为严格的 YYYY-MM-DD 格式。"""
    return bool(_DATE_PATTERN.match(date_str))


class InvalidSymbolError(ValueError):
    """symbol 未通过白名单校验时抛出。"""


class InvalidDateError(ValueError):
    """date_str 未通过白名单校验时抛出。"""


def _require_valid_symbol(symbol: str) -> None:
    if not validate_symbol(symbol):
        raise InvalidSymbolError(
            f"symbol 未通过白名单校验（只允许大写字母+数字，2-20字符）：{symbol!r}"
        )


def _require_valid_date_str(date_str: str) -> None:
    if not validate_date_str(date_str):
        raise InvalidDateError(
            f"date_str 未通过白名单校验（必须是 YYYY-MM-DD 格式）：{date_str!r}"
        )


def _build_exclude_clause(exclude_event_times: set | None) -> str:
    """构造排除隔离记录的 SQL WHERE 片段。

    exclude_event_times 为空/None 时返回永真条件（不排除任何行）。
    由于 event_time 集合来自内部计算（非用户输入），这里用字符串格式化
    是可接受的；symbol/date 等真正的外部输入已在别处做白名单校验。
    """
    if not exclude_event_times:
        return "1=1"
    naive_times = [to_naive_utc(t) for t in exclude_event_times]
    values = ", ".join(f"TIMESTAMP '{t.isoformat(sep=' ')}'" for t in naive_times)
    return f"r.event_time NOT IN ({values})"


def build_duckdb_glob_path(data_root: str, table_name: str, symbol: str, layer: str = "clean") -> str:
    """构造 DuckDB 查询用的 glob 路径，统一使用正斜杠（三.5 要求）。

    Windows 上 os.path.join 会产生反斜杠路径，直接拼进 DuckDB SQL 字符串
    可能被解析错误（反斜杠在 SQL 字符串里有转义含义），因此统一转换为
    正斜杠后再使用。
    """
    _require_valid_symbol(symbol)
    raw_path = os.path.join(data_root, layer, table_name, f"symbol={symbol}", "date=*", "part.parquet")
    return raw_path.replace("\\", "/")


def atomic_write_parquet(table: "pa.Table", target_path: str) -> None:
    """原子写入 Parquet 文件：先写 .tmp 再 os.replace，不留半截文件。

    - 写入过程中如果进程崩溃，磁盘上只会有一个 .tmp 文件（内容可能不完整），
      不会有命名为最终文件名的半截 Parquet——任何读取 part.parquet 的逻辑
      永远只会看到完整写入过的版本或者完全不存在，不存在"读到一半"的情况。
    - Windows 上如果目标文件正被其他进程（如正在读取的查询）占用，
      os.replace 可能抛 PermissionError；这里做有限次重试，仍失败则
      保留 .tmp 文件（不删除，便于排查）并把原始异常重新抛出，不吞异常。
    """
    target_dir = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(target_dir, exist_ok=True)

    tmp_path = os.path.join(target_dir, f".{os.path.basename(target_path)}.{uuid.uuid4().hex}.tmp")

    pq.write_table(table, tmp_path)

    last_error: Exception | None = None
    for attempt in range(1, _ATOMIC_REPLACE_MAX_RETRIES + 1):
        try:
            os.replace(tmp_path, target_path)
            return
        except PermissionError as exc:
            last_error = exc
            logger.warning(
                "os.replace 第 %d 次尝试失败（目标文件可能被占用）：%s，%.2f 秒后重试。",
                attempt, exc, _ATOMIC_REPLACE_RETRY_DELAY_SECONDS,
            )
            time.sleep(_ATOMIC_REPLACE_RETRY_DELAY_SECONDS)

    logger.error(
        "os.replace 重试 %d 次仍失败，保留临时文件 %s，不删除以便排查：%s",
        _ATOMIC_REPLACE_MAX_RETRIES, tmp_path, last_error,
    )
    raise last_error


def cleanup_stale_tmp_files(data_root: str) -> int:
    """启动时清理遗留的 .tmp 文件（上次运行异常退出可能留下）。

    Returns:
        清理掉的文件数量。
    """
    count = 0
    for root, _dirs, files in os.walk(data_root):
        for f in files:
            if f.endswith(".tmp") and f.startswith("."):
                try:
                    os.remove(os.path.join(root, f))
                    count += 1
                except OSError as exc:
                    logger.warning("清理遗留临时文件失败：%s（%s）", f, exc)
    if count:
        logger.info("启动时清理了 %d 个遗留的 .tmp 文件。", count)
    return count


class StorageLayer:
    """Raw/Clean/Quarantine 分层存储的统一读写入口。"""

    def __init__(self, data_root: str = DEFAULT_DATA_ROOT):
        self._data_root = data_root

    # ------------------------------------------------------------------
    # Raw 层写入（原样写入，不修改，作为证据——二节要求）
    # ------------------------------------------------------------------

    def write_raw_ohlcv(self, records: list[CryptoOhlcv1m]) -> str | None:
        """把一批 K 线记录原样写入 Raw 层，按 symbol + 日期（UTC）分区。

        不对记录做任何修改（不去重、不打标、不隔离）——Raw 层的职责是
        完整保留"系统实际收到过什么"，作为可追溯、可重放的证据。
        """
        if not records:
            return None

        groups: dict[tuple[str, str], list[CryptoOhlcv1m]] = {}
        for r in records:
            _require_valid_symbol(r.symbol)
            date_str = r.event_time.astimezone(timezone.utc).date().isoformat()
            key = (r.symbol, date_str)
            groups.setdefault(key, []).append(r)

        table_root = os.path.join(self._data_root, "raw", "crypto_ohlcv_1m")
        for (symbol, date_str), group_records in groups.items():
            partition_dir = os.path.join(
                table_root, f"symbol={symbol}", f"date={date_str}"
            )
            os.makedirs(partition_dir, exist_ok=True)

            ingested_epoch_ms = int(
                max(r.ingested_at for r in group_records).timestamp() * 1000
            )
            part_path = os.path.join(partition_dir, f"part-{ingested_epoch_ms}.parquet")

            table = self._ohlcv_records_to_arrow_table(group_records)
            atomic_write_parquet(table, part_path)

        return table_root

    def write_raw_derivatives(self, records: list[CryptoDerivative]) -> str | None:
        """把一批衍生品记录写入 Raw 层，按 symbol + metric_type + 日期分区。"""
        if not records:
            return None

        groups: dict[tuple[str, str, str], list[CryptoDerivative]] = {}
        for r in records:
            _require_valid_symbol(r.symbol)
            date_str = r.event_time.astimezone(timezone.utc).date().isoformat()
            key = (r.symbol, r.metric_type.value, date_str)
            groups.setdefault(key, []).append(r)

        table_root = os.path.join(self._data_root, "raw", "crypto_derivatives")
        for (symbol, metric_type, date_str), group_records in groups.items():
            partition_dir = os.path.join(
                table_root,
                f"symbol={symbol}",
                f"metric_type={metric_type}",
                f"date={date_str}",
            )
            os.makedirs(partition_dir, exist_ok=True)

            ingested_epoch_ms = int(
                max(r.ingested_at for r in group_records).timestamp() * 1000
            )
            part_path = os.path.join(partition_dir, f"part-{ingested_epoch_ms}.parquet")

            table = self._derivative_records_to_arrow_table(group_records)
            atomic_write_parquet(table, part_path)

        return table_root

    # ------------------------------------------------------------------
    # Quarantine 层写入（非法 OHLC 隔离区）
    # ------------------------------------------------------------------

    def write_quarantine_ohlcv(self, symbol: str, date_str: str, records: list[CryptoOhlcv1m]) -> int:
        """把非法 OHLC 记录写入隔离区，不进入 Clean 层。"""
        _require_valid_symbol(symbol)
        _require_valid_date_str(date_str)
        if not records:
            return 0

        quarantine_dir = os.path.join(
            self._data_root, "quarantine", "crypto_ohlcv_1m", f"symbol={symbol}", f"date={date_str}"
        )
        os.makedirs(quarantine_dir, exist_ok=True)
        quarantine_path = os.path.join(quarantine_dir, "part.parquet")

        table = self._ohlcv_records_to_arrow_table(records)
        atomic_write_parquet(table, quarantine_path)
        logger.warning("写入 %d 条非法 OHLC 记录到隔离区：%s", len(records), quarantine_path)
        return len(records)

    # ------------------------------------------------------------------
    # Raw → Clean 物化（幂等去重 + available_at 稳定性 + revised 检测）
    # ------------------------------------------------------------------

    def materialize_clean_ohlcv(
        self, symbol: str, date_str: str, exclude_event_times: set | None = None
    ) -> int:
        """把指定 symbol + 日期分区下的全部 Raw part 文件物化为 Clean 层的单一文件
        （quarantine_event_times 中列出的 event_time 会被排除，不进入 Clean）。

        去重与 available_at 稳定性规则（一.1，本次修复的核心）：
        - 去重键仍是 event_time；数值字段（open/high/low/close/volume 等）
          取 ingested_at 最新的一条——这保证"重复采集后数据内容是最新的"。
        - **但 available_at 不跟着数值字段走**：它取该 event_time 下所有
          历史记录中"最早的非回补记录"的 available_at；如果该 event_time
          只有回补（BACKFILLED）记录、没有任何实时记录，才使用回补记录的
          available_at。这保证同一根 K 线无论被重复采集多少次，它在"什么
          时候变得可用于回测"这件事上的答案永远不变——这正是 Point-in-Time
          正确性的核心要求：不能因为我们今天又采集了一次旧数据，就让历史上
          某个时刻的回测结果发生变化。
        - 如果同一 event_time 的多次记录数值不一致（例如 close 变了），
          标记为 QualityFlag.REVISED，不静默覆盖；该标记由 quality 模块
          的 check_revised_values 检测，在物化前完成（见
          ingest_with_quality_pipeline）。本方法只负责 available_at 的
          稳定性与数值字段的选择，revised 标记的写入由上层传入已经打好
          标的记录来实现（本方法读取 Raw 层的 Parquet 文件，无法在 SQL
          层面感知 Python 侧的 revised 判定逻辑，因此 revised 检测必须
          在写入 Raw 之前，由调用方在 Python 层完成并把结果写回）。

        Args:
            symbol: 交易对代码。
            date_str: UTC 日期字符串，如 "2026-12-01"。

        Returns:
            物化后 Clean 层该分区的记录行数。
        """
        _require_valid_symbol(symbol)
        _require_valid_date_str(date_str)

        raw_dir = os.path.join(
            self._data_root, "raw", "crypto_ohlcv_1m", f"symbol={symbol}", f"date={date_str}"
        )
        clean_dir = os.path.join(
            self._data_root,
            "clean",
            "crypto_ohlcv_1m",
            f"symbol={symbol}",
            f"date={date_str}",
        )
        os.makedirs(clean_dir, exist_ok=True)
        clean_path = os.path.join(clean_dir, "part.parquet")

        if not os.path.isdir(raw_dir):
            return 0

        part_files = [
            os.path.join(raw_dir, f) for f in os.listdir(raw_dir) if f.endswith(".parquet")
        ]
        if not part_files:
            return 0

        file_list_sql = ", ".join(f"'{p.replace(chr(92), '/')}'" for p in part_files)

        con = duckdb.connect()
        try:
            # 第一步：数值字段取 ingested_at 最新的一条（原有逻辑保留）。
            # 第二步：available_at 单独计算——取每个 event_time 下，
            #   「非回补记录（quality_flag != 'backfilled'）中 available_at 最小的一条」，
            #   若该 event_time 下全部都是回补记录，则取回补记录里 available_at 最小的一条。
            query = f"""
                WITH all_rows AS (
                    SELECT * FROM read_parquet([{file_list_sql}]) r
                    WHERE {_build_exclude_clause(exclude_event_times)}
                ),
                latest_values AS (
                    SELECT * EXCLUDE (rn) FROM (
                        SELECT *,
                               ROW_NUMBER() OVER (
                                   PARTITION BY event_time
                                   ORDER BY ingested_at DESC
                               ) AS rn
                        FROM all_rows
                    )
                    WHERE rn = 1
                ),
                non_backfill_available_at AS (
                    SELECT event_time, MIN(available_at) AS stable_available_at
                    FROM all_rows
                    WHERE quality_flag != 'backfilled'
                    GROUP BY event_time
                ),
                backfill_only_available_at AS (
                    SELECT event_time, MIN(available_at) AS stable_available_at
                    FROM all_rows
                    GROUP BY event_time
                ),
                stable_available_at AS (
                    SELECT
                        COALESCE(n.event_time, b.event_time) AS event_time,
                        COALESCE(n.stable_available_at, b.stable_available_at) AS stable_available_at
                    FROM backfill_only_available_at b
                    LEFT JOIN non_backfill_available_at n ON n.event_time = b.event_time
                )
                SELECT
                    lv.* EXCLUDE (available_at),
                    s.stable_available_at AS available_at
                FROM latest_values lv
                JOIN stable_available_at s ON s.event_time = lv.event_time
                ORDER BY lv.event_time
            """
            result_table = con.execute(query).arrow()
        finally:
            con.close()

        atomic_write_parquet(result_table, clean_path)
        return result_table.num_rows

    # ------------------------------------------------------------------
    # 查询入口
    # ------------------------------------------------------------------

    def query_clean_ohlcv(
        self,
        symbol: str,
        as_of: datetime | None = None,
    ) -> "duckdb.DuckDBPyRelation":
        """从 Clean 层查询指定 symbol 的全部分区数据，可选按 available_at 过滤。"""
        _require_valid_symbol(symbol)
        clean_glob = build_duckdb_glob_path(self._data_root, "crypto_ohlcv_1m", symbol, "clean")
        con = duckdb.connect()
        # 回归修复（2026-12-06，与 query_raw_derivatives 同一类问题）：当该 symbol
        # 在 Clean 层完全没有任何分区文件时（例如全新的空 data_root），
        # read_parquet() 对零匹配的 glob 会抛 duckdb.IOException，而不是像
        # query_clean_ohlcv_partition 那样优雅返回空结果。这里显式检测后
        # 提前返回空结果（列结构与真实表一致），调用方可以正常按列名取值。
        import glob as _glob_module
        if not _glob_module.glob(clean_glob):
            empty_columns = (
                "event_time, exchange_time, received_at, available_at, ingested_at, "
                "asset_class, symbol, source, open, high, low, close, volume, "
                "quote_volume, trade_count, quality_flag"
            )
            return con.execute(
                f"""
                SELECT {empty_columns}
                FROM (SELECT NULL::TIMESTAMP AS event_time, NULL::TIMESTAMP AS exchange_time,
                             NULL::TIMESTAMP AS received_at, NULL::TIMESTAMP AS available_at,
                             NULL::TIMESTAMP AS ingested_at, NULL::VARCHAR AS asset_class,
                             NULL::VARCHAR AS symbol, NULL::VARCHAR AS source,
                             NULL::DOUBLE AS open, NULL::DOUBLE AS high, NULL::DOUBLE AS low,
                             NULL::DOUBLE AS close, NULL::DOUBLE AS volume,
                             NULL::DOUBLE AS quote_volume, NULL::BIGINT AS trade_count,
                             NULL::VARCHAR AS quality_flag)
                WHERE 1=0
                """
            )
        if as_of is not None:
            cutoff = to_naive_utc(as_of)
            query = f"""
                SELECT * FROM read_parquet('{clean_glob}')
                WHERE available_at <= ?
                ORDER BY event_time
            """
            return con.execute(query, [cutoff])
        else:
            query = f"SELECT * FROM read_parquet('{clean_glob}') ORDER BY event_time"
        return con.execute(query)

    def query_raw_derivatives(
        self,
        symbol: str,
        metric_type: str,
        as_of: datetime | None = None,
    ) -> "duckdb.DuckDBPyRelation":
        """从 Raw 层查询指定 symbol + metric_type 的衍生品数据，可选按 available_at 过滤。

        衍生品目前只落到 Raw 层（未物化 Clean 层，见 materialize_clean_ohlcv 的说明：
        该方法只处理 crypto_ohlcv_1m，衍生品没有对应的去重/打标物化流程）。Raw 层本身
        允许同一 (symbol, event_time) 的多次采集重复写入，这里用 DISTINCT ON 风格的
        窗口函数按 event_time 取 ingested_at 最新的一条，避免下游（如资金费率计提）
        重复计数同一结算时点。available_at 的 PIT 过滤与 crypto_ohlcv_1m 一致，
        遵循 docs/time_spec.md 的 `available_at <= t` 铁律。

        Returns:
            一个 DuckDB relation。当该 symbol+metric_type 完全没有被采集过
            （衍生品目录不存在任何文件）时，返回的 relation 带有正确的列结构
            （event_time/available_at/value 等），只是 0 行——调用方可以照常
            用 .fetchall() + .description 取列名，不需要特殊处理空目录场景。
        """
        _require_valid_symbol(symbol)
        if metric_type not in ("funding_rate", "open_interest"):
            raise ValueError(f"metric_type 必须是 funding_rate 或 open_interest，收到：{metric_type!r}")
        # 衍生品数据可能完全没有被采集过（例如本机衍生品接口不可达，见已知缺口记录）。
        # read_parquet() 对一个没有任何文件匹配的 glob 会抛 duckdb.IOException，而不是
        # 返回空结果——这与 Clean 层 OHLCV 查询（query_clean_ohlcv_partition 等）在文件
        # 不存在时优雅返回空结果的行为不一致。这里显式检测后提前返回空结果，对齐语义。
        import glob as _glob_module
        raw_glob = os.path.join(
            self._data_root, "raw", "crypto_derivatives", f"symbol={symbol}",
            f"metric_type={metric_type}", "date=*", "part-*.parquet",
        ).replace("\\", "/")
        con = duckdb.connect()
        if not _glob_module.glob(raw_glob):
            # 没有任何文件匹配：不能直接 read_parquet()（会抛 IOException），也不能用
            # "SELECT 1" 这种占位查询（列结构与真实表不符，下游按列名取值会 KeyError）。
            # 用 CryptoDerivative 的字段定义构造一个空的、列结构正确的结果。
            empty_columns = (
                "event_time, exchange_time, received_at, available_at, ingested_at, "
                "asset_class, symbol, source, metric_type, value, quality_flag"
            )
            return con.execute(
                f"""
                SELECT {empty_columns}
                FROM (SELECT NULL::TIMESTAMP AS event_time, NULL::TIMESTAMP AS exchange_time,
                             NULL::TIMESTAMP AS received_at, NULL::TIMESTAMP AS available_at,
                             NULL::TIMESTAMP AS ingested_at, NULL::VARCHAR AS asset_class,
                             NULL::VARCHAR AS symbol, NULL::VARCHAR AS source,
                             NULL::VARCHAR AS metric_type, NULL::DOUBLE AS value,
                             NULL::VARCHAR AS quality_flag)
                WHERE 1=0
                """
            )
        dedup_cte = f"""
            WITH ranked AS (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY event_time ORDER BY ingested_at DESC
                ) AS rn
                FROM read_parquet('{raw_glob}')
            )
            SELECT * EXCLUDE (rn) FROM ranked WHERE rn = 1
        """
        if as_of is not None:
            cutoff = to_naive_utc(as_of)
            query = f"SELECT * FROM ({dedup_cte}) WHERE available_at <= ? ORDER BY event_time"
            return con.execute(query, [cutoff])
        return con.execute(f"SELECT * FROM ({dedup_cte}) ORDER BY event_time")

    def query_clean_ohlcv_partition(
        self, symbol: str, date_str: str
    ) -> "duckdb.DuckDBPyRelation":
        """查询指定 symbol + 日期分区的 Clean 数据（用于整日质量检查）。"""
        _require_valid_symbol(symbol)
        _require_valid_date_str(date_str)
        clean_path = os.path.join(
            self._data_root, "clean", "crypto_ohlcv_1m", f"symbol={symbol}", f"date={date_str}", "part.parquet"
        ).replace("\\", "/")
        con = duckdb.connect()
        if not os.path.exists(clean_path.replace("/", os.sep)):
            return con.execute("SELECT * FROM (SELECT 1) WHERE 1=0")  # 空结果，保持接口一致
        return con.execute(f"SELECT * FROM read_parquet('{clean_path}') ORDER BY event_time")

    def get_latest_clean_event_time(self, symbol: str) -> datetime | None:
        """查询 Clean 层中指定 symbol 的最新 event_time（用于 --loop 模式续传起点）。"""
        _require_valid_symbol(symbol)
        clean_glob = build_duckdb_glob_path(self._data_root, "crypto_ohlcv_1m", symbol, "clean")
        con = duckdb.connect()
        try:
            result = con.execute(
                f"SELECT MAX(event_time) AS max_et FROM read_parquet('{clean_glob}')"
            ).fetchone()
        except duckdb.IOException:
            return None
        finally:
            con.close()
        if result is None or result[0] is None:
            return None
        return result[0].replace(tzinfo=timezone.utc)

    def read_raw_ohlcv_partition(self, symbol: str, date_str: str) -> list[CryptoOhlcv1m]:
        """读取指定 symbol + 日期分区下全部 Raw part 文件的原始记录（未去重）。

        用于物化前的重复检测——物化会把同一 event_time 的多条记录去重合并，
        所以"这个 event_time 到底被重复采集过几次"这个信息只存在于 Raw 层，
        必须在物化之前读取才能看到。
        """
        from common.schema import AssetClass as _AC

        _require_valid_symbol(symbol)
        _require_valid_date_str(date_str)

        raw_dir = os.path.join(
            self._data_root, "raw", "crypto_ohlcv_1m", f"symbol={symbol}", f"date={date_str}"
        )
        if not os.path.isdir(raw_dir):
            return []
        part_files = [os.path.join(raw_dir, f) for f in os.listdir(raw_dir) if f.endswith(".parquet")]
        if not part_files:
            return []

        file_list_sql = ", ".join(f"'{p.replace(chr(92), chr(47))}'" for p in part_files)
        con = duckdb.connect()
        try:
            df = con.execute(
                f"SELECT * FROM read_parquet([{file_list_sql}]) ORDER BY event_time"
            ).fetchdf()
        finally:
            con.close()

        records = []
        for _, row in df.iterrows():
            records.append(
                CryptoOhlcv1m(
                    event_time=row["event_time"].to_pydatetime().replace(tzinfo=timezone.utc),
                    exchange_time=row["exchange_time"].to_pydatetime().replace(tzinfo=timezone.utc),
                    received_at=row["received_at"].to_pydatetime().replace(tzinfo=timezone.utc),
                    available_at=row["available_at"].to_pydatetime().replace(tzinfo=timezone.utc),
                    ingested_at=row["ingested_at"].to_pydatetime().replace(tzinfo=timezone.utc),
                    asset_class=_AC(row["asset_class"]),
                    symbol=row["symbol"],
                    source=row["source"],
                    open=row["open"], high=row["high"], low=row["low"], close=row["close"],
                    volume=row["volume"], quote_volume=row["quote_volume"],
                    trade_count=int(row["trade_count"]),
                    quality_flag=QualityFlag(row["quality_flag"]),
                )
            )
        return records

    def get_existing_records_by_event_time(
        self, symbol: str, date_str: str
    ) -> dict[datetime, CryptoOhlcv1m]:
        """读取指定分区已存在的 Clean 记录，按 event_time 建立索引，用于 revised 检测。"""
        from common.schema import AssetClass as _AC

        df = self.query_clean_ohlcv_partition(symbol, date_str).fetchdf()
        result: dict[datetime, CryptoOhlcv1m] = {}
        for _, row in df.iterrows():
            event_time = row["event_time"].to_pydatetime().replace(tzinfo=timezone.utc)
            result[event_time] = CryptoOhlcv1m(
                event_time=event_time,
                exchange_time=row["exchange_time"].to_pydatetime().replace(tzinfo=timezone.utc),
                received_at=row["received_at"].to_pydatetime().replace(tzinfo=timezone.utc),
                available_at=row["available_at"].to_pydatetime().replace(tzinfo=timezone.utc),
                ingested_at=row["ingested_at"].to_pydatetime().replace(tzinfo=timezone.utc),
                asset_class=_AC(row["asset_class"]),
                symbol=row["symbol"],
                source=row["source"],
                open=row["open"], high=row["high"], low=row["low"], close=row["close"],
                volume=row["volume"], quote_volume=row["quote_volume"],
                trade_count=int(row["trade_count"]),
                quality_flag=QualityFlag(row["quality_flag"]),
            )
        return result

    # ------------------------------------------------------------------
    # Arrow 转换辅助
    # ------------------------------------------------------------------

    @staticmethod
    def _ohlcv_records_to_arrow_table(records: list[CryptoOhlcv1m]) -> pa.Table:
        rows = [r.to_record() for r in records]
        return pa.Table.from_pylist(rows)

    @staticmethod
    def _derivative_records_to_arrow_table(records: list[CryptoDerivative]) -> pa.Table:
        rows = [r.to_record() for r in records]
        return pa.Table.from_pylist(rows)


def replay_clean_from_raw(
    storage: StorageLayer,
    symbol: str,
    date_str: str,
    thresholds=None,
) -> dict:
    """从 Raw 层完整重放出 Clean 层：重跑隔离检查 + 物化 + 质量打标。

    与单独调用 StorageLayer.materialize_clean_ohlcv() 不同——那个方法只做
    "去重物化"，不会重新判断哪些记录是非法 OHLC（会被隔离）、也不会重新
    计算 extreme_move/volume_outlier/duplicate_resolved 等打标。这意味着
    如果只调用 materialize_clean_ohlcv() 来"重放"，结果会把 Raw 里原本
    应该被隔离的非法记录也物化进 Clean，并且把所有历史打标重置为 'ok'——
    这不是真正的"重放"，只是重新做了一次最基础的去重。

    本函数是"重放"这个词真正应该做的事：完整重新执行一次
    ingest_with_quality_pipeline() 的核心步骤（隔离 → 物化 → 整日质量检查 →
    打标回写），但输入是 Raw 层已存在的全部记录，而不是"新采集到的记录"。
    这样 Phase 1 验收标准"从 Raw 重放得到的 Clean 与原 Clean 逐行一致"
    才是对"完整流水线重放"的真实验证，而不是对"物化这一个子步骤"的验证。

    Args:
        storage: StorageLayer 实例。
        symbol: 交易对代码。
        date_str: UTC 日期字符串。
        thresholds: 质量检查阈值配置。

    Returns:
        与 ingest_with_quality_pipeline 结构一致的单日结果字典。
    """
    raw_records = storage.read_raw_ohlcv_partition(symbol, date_str)
    if not raw_records:
        return {"dates": [], "clean_rows": 0, "quarantined_rows": 0, "quality_summaries": {}}

    # 重放时，"新记录"就是 Raw 层的全部历史记录——不存在"已有 Clean 记录"
    # 这个概念（我们正是要重新生成 Clean），所以 revised 检测这里没有意义
    # （没有可比较的"旧 Clean 值"），直接走隔离 + 物化 + 质量检查 + 打标。
    # 复用 ingest_with_quality_pipeline 的核心逻辑，但先清空该分区的 Clean
    # 文件，避免 get_existing_records_by_event_time 读到"重放前"的旧 Clean
    # 内容干扰 revised 判断。
    clean_path = os.path.join(
        storage._data_root, "clean", "crypto_ohlcv_1m", f"symbol={symbol}", f"date={date_str}", "part.parquet"
    )
    if os.path.exists(clean_path):
        os.remove(clean_path)

    return ingest_with_quality_pipeline(storage, symbol, raw_records, thresholds, _skip_raw_write=True)


def ingest_with_quality_pipeline(
    storage: StorageLayer,
    symbol: str,
    new_records: list[CryptoOhlcv1m],
    thresholds=None,
    _skip_raw_write: bool = False,
) -> dict:
    """完整的"采集 → Raw → 质量检查（整日分区) → 打标 → Clean/Quarantine"流水线。

    对应二节要求的执行顺序：
        采集 → 原始数据原样写入 Raw（不修改，作为证据）
             → 对该日去重后的整日分区运行质量检查（不是只查本次新拉的批次）
             → 打标
             → 写入 Clean（非法 OHLC 记录写入 quarantine，不进 Clean）

    Args:
        storage: StorageLayer 实例。
        symbol: 交易对代码。
        new_records: 本次新采集到的记录（尚未经过任何质量处理）。
        thresholds: 质量检查阈值配置（quality.checks.QualityThresholds）。
        _skip_raw_write: 内部参数，仅供 replay_clean_from_raw() 使用——重放场景下
            Raw 层已经存在这些记录（它们本来就是从 Raw 读出来的），不需要再写一次。
            外部调用方不应传这个参数。

    Returns:
        {"dates": [...], "clean_rows": int, "quarantined_rows": int,
         "quality_summaries": {date_str: QualitySummary}}
    """
    from quality.checks import (
        apply_quality_flags,
        check_revised_values,
        check_duplicates,
        run_quality_checks_on_partition,
        validate_ohlc_integrity,
    )

    if not new_records:
        return {"dates": [], "clean_rows": 0, "quarantined_rows": 0, "quality_summaries": {}}

    # 1. 原始数据原样写入 Raw，不做任何修改（证据层）。重放场景跳过这一步
    #    （数据本来就来自 Raw，重写一次没有意义，还会产生多余的 part 文件）。
    if not _skip_raw_write:
        storage.write_raw_ohlcv(new_records)

    dates = sorted({r.event_time.astimezone(timezone.utc).date().isoformat() for r in new_records})

    total_clean_rows = 0
    total_quarantined_rows = 0
    quality_summaries = {}

    for date_str in dates:
        # 2. revised 检测：与该分区已存在的 Clean 记录比对数值是否变化。
        existing_by_event_time = storage.get_existing_records_by_event_time(symbol, date_str)
        day_new_records = [
            r for r in new_records
            if r.event_time.astimezone(timezone.utc).date().isoformat() == date_str
        ]
        revised_issues = check_revised_values(existing_by_event_time, day_new_records)

        # 3. 非法 OHLC 隔离（在打标之前，隔离的记录不参与后续任何统计）。
        valid_records, quarantined_records = validate_ohlc_integrity(day_new_records)
        if quarantined_records:
            storage.write_quarantine_ohlcv(symbol, date_str, quarantined_records)
            total_quarantined_rows += len(quarantined_records)
        quarantined_event_times = {r.event_time for r in quarantined_records}

        # 3b. 重复检测必须在"物化前的 Raw 层全部记录"上做，而不是物化后的
        #     Clean 层——物化阶段本身就会把重复的 event_time 去重合并成一条，
        #     所以如果检测发生在物化之后，重复问题永远查不到（这是本次冒烟
        #     测试发现的真实缺口）。这里读取该分区全部 Raw part 文件，统计
        #     每个 event_time 出现的次数。
        raw_rows_for_duplicate_check = storage.read_raw_ohlcv_partition(symbol, date_str)
        duplicate_issues = check_duplicates(raw_rows_for_duplicate_check)

        # 4. 物化进 Clean，显式排除本次隔离的 event_time（Raw 层已原样保留
        #    这些记录作为证据，但它们不应出现在 Clean 层里）。
        clean_rows = storage.materialize_clean_ohlcv(
            symbol, date_str, exclude_event_times=quarantined_event_times
        )

        # 5. 整日分区质量检查（而不是只看本次新拉的批次）。
        summary = run_quality_checks_on_partition(storage, symbol, date_str, thresholds)
        if revised_issues:
            summary.issues.extend(revised_issues)
        if duplicate_issues:
            # 避免与 run_quality_checks_on_partition 内部可能产生的 duplicate
            # 判断重复叠加（Clean 层物化后通常不会再有重复，但防御性去重）。
            existing_types_and_times = {(i.issue_type, i.event_time) for i in summary.issues}
            for di in duplicate_issues:
                if (di.issue_type, di.event_time) not in existing_types_and_times:
                    summary.issues.append(di)
        quality_summaries[date_str] = summary

        # 6. 把检查结果真实落盘：读出整日 Clean 记录，打标，再原子写回。
        #    这一步正是本次修复要解决的"quality_flag 未回写"缺口
        #    （见 docs/history/REVIEW_NOTES.md 第 d 节）。
        existing_clean_records = list(
            storage.get_existing_records_by_event_time(symbol, date_str).values()
        )
        if existing_clean_records:
            flagged_records = apply_quality_flags(existing_clean_records, summary)
            flagged_records.sort(key=lambda r: r.event_time)
            table = storage._ohlcv_records_to_arrow_table(flagged_records)
            clean_path = os.path.join(
                storage._data_root, "clean", "crypto_ohlcv_1m",
                f"symbol={symbol}", f"date={date_str}", "part.parquet",
            )
            atomic_write_parquet(table, clean_path)

        total_clean_rows += clean_rows

    return {
        "dates": dates,
        "clean_rows": total_clean_rows,
        "quarantined_rows": total_quarantined_rows,
        "quality_summaries": quality_summaries,
    }
