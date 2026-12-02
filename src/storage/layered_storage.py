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

幂等写入规则（对应 Phase 1 验收标准"重复采集两次结果完全一致"）：
    Raw 层允许同一时间范围被多次写入产生多个 part 文件（每次采集留痕，便于审计）；
    真正的去重/幂等发生在 Raw → Clean 的物化过程：以
    (symbol, event_time) 为主键，重复记录保留 ingested_at 最新的一条，
    并将其余重复记录标记为质量问题（交给 quality 模块处理 quality_flag）。
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from common.schema import CryptoDerivative, CryptoOhlcv1m, to_naive_utc

DEFAULT_DATA_ROOT = "data"


class StorageLayer:
    """Raw/Clean 分层存储的统一读写入口。"""

    def __init__(self, data_root: str = DEFAULT_DATA_ROOT):
        self._data_root = data_root

    # ------------------------------------------------------------------
    # Raw 层写入
    # ------------------------------------------------------------------

    def write_raw_ohlcv(self, records: list[CryptoOhlcv1m]) -> str | None:
        """把一批 K 线记录写入 Raw 层，按 symbol + 日期（UTC）分区。

        同一批记录可能跨越多个日期分区（例如拉取了跨午夜的时间范围），
        本方法会自动按 event_time 的 UTC 日期拆分写入对应分区目录。

        Args:
            records: 待写入的记录列表；为空列表时直接返回 None，不创建空文件。

        Returns:
            写入的分区目录根路径（用于日志/调试），记录为空时返回 None。
        """
        if not records:
            return None

        groups: dict[tuple[str, str], list[CryptoOhlcv1m]] = {}
        for r in records:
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
            pq.write_table(table, part_path)

        return table_root

    def write_raw_derivatives(self, records: list[CryptoDerivative]) -> str | None:
        """把一批衍生品记录写入 Raw 层，按 symbol + metric_type + 日期分区。"""
        if not records:
            return None

        groups: dict[tuple[str, str, str], list[CryptoDerivative]] = {}
        for r in records:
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
            pq.write_table(table, part_path)

        return table_root

    # ------------------------------------------------------------------
    # Raw → Clean 物化（幂等去重）
    # ------------------------------------------------------------------

    def materialize_clean_ohlcv(self, symbol: str, date_str: str) -> int:
        """把指定 symbol + 日期分区下的全部 Raw part 文件物化为 Clean 层的单一文件。

        去重规则：以 event_time 为主键，同一 event_time 若出现在多个 part
        文件中（例如同一时间范围被重复采集两次），保留 ingested_at 最新的
        一条，这就是"重复运行不产生重复数据"的幂等实现。

        Args:
            symbol: 交易对代码。
            date_str: UTC 日期字符串，如 "2026-12-01"。

        Returns:
            物化后 Clean 层该分区的记录行数。
        """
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

        con = duckdb.connect()
        try:
            file_list_sql = ", ".join(f"'{p}'" for p in part_files)
            query = f"""
                SELECT * EXCLUDE (rn) FROM (
                    SELECT *,
                           ROW_NUMBER() OVER (
                               PARTITION BY event_time
                               ORDER BY ingested_at DESC
                           ) AS rn
                    FROM read_parquet([{file_list_sql}])
                )
                WHERE rn = 1
                ORDER BY event_time
            """
            result_table = con.execute(query).arrow()
        finally:
            con.close()

        pq.write_table(result_table, clean_path)
        return result_table.num_rows

    # ------------------------------------------------------------------
    # 查询入口
    # ------------------------------------------------------------------

    def query_clean_ohlcv(
        self,
        symbol: str,
        as_of: datetime | None = None,
    ) -> "duckdb.DuckDBPyRelation":
        """从 Clean 层查询指定 symbol 的全部分区数据，可选按 available_at 过滤。

        符合 docs/time_spec.md §3 的查询层约束：对外提供的查询接口必须
        支持显式的 as_of 截止时间过滤，不允许裸读整张表。

        Args:
            symbol: 交易对代码。
            as_of: 截止时间（Point-in-Time），为 None 时不过滤（返回全部历史）。

        Returns:
            DuckDB relation，调用方可进一步 .df() / .arrow() / .fetchall()。
        """
        clean_glob = os.path.join(
            self._data_root, "clean", "crypto_ohlcv_1m", f"symbol={symbol}", "date=*", "part.parquet"
        )
        con = duckdb.connect()
        if as_of is not None:
            # 用参数绑定传递截止时间，避免手工拼接的时间字符串字面量在
            # TIMESTAMP / TIMESTAMPTZ 类型推断上与 Parquet 实际列类型不一致。
            # 存储层内部约定：Parquet 里的时间列是不带时区的裸 UTC 数值
            # （见 common.schema.to_naive_utc），这里把 as_of 转换成同样的
            # 形式再比较，两边类型完全一致，不存在时区类型不匹配的问题。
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
