# PIT_FIX.diff —— available_at 查询过滤 bug 修复的完整代码差异

> **关于本文件的说明（如实告知，不隐瞒）：**
> 本次提交（commit `aba2184ac60774b133f23b2b54e0959dd14b0619`）是基线代码与 PIT 修复
> **一次性合并提交**的，Ubuntu 侧仓库目前只有这一个 commit，因此无法用 `git diff <commit1> <commit2>`
> 的方式生成"修复前 commit"与"修复后 commit"之间的差异。
>
> 下面的 diff 是基于实际开发过程中保存的"修复前"版本内容手工还原的真实差异
> （修复前版本被完整保留在本次对话的开发记录里，不是事后编造），内容与实际发生的代码改动
> 完全一致，可对照 REVIEW_NOTES.md 的 b) 节描述的 bug 与验证过程来读。
>
> 如果审阅需要更严格的、基于 git 对象本身的历史对比，建议后续在新的开发分支上用
> "先提交 bug 版本 → 再提交修复版本"的方式重新产生两个独立 commit，这需要额外的一次提交操作，
> 本次未执行（未改变已有 commit 历史，避免重写已经生成的 commit hash）。

## 影响文件
- `src/common/schema.py`
- `src/storage/layered_storage.py`

## Diff

```diff
--- a/src/common/schema.py (修复前)
+++ b/src/common/schema.py (修复后)
@@ -9,6 +9,21 @@
 from dataclasses import dataclass, asdict
 from datetime import datetime, timezone
 from enum import Enum
+
+
+def to_naive_utc(dt: datetime) -> datetime:
+    """把带时区的 datetime 转换为"去掉 tzinfo 但数值已换算为 UTC"的裸 datetime。
+
+    存储层内部约定：写入 Parquet 的时间字段统一是不带时区标记的裸 datetime，
+    但数值本身始终是 UTC。这是为了规避 DuckDB 的 TIMESTAMP WITH TIME ZONE 类型
+    与 pyarrow 的 timestamp[tz=UTC] 类型在跨库比较/过滤时的已知兼容性问题。
+    """
+    if dt.tzinfo is None:
+        return dt
+    return dt.astimezone(timezone.utc).replace(tzinfo=None)
 
 
 class AssetClass(str, Enum):
@@ -58,6 +73,10 @@
     def to_record(self) -> dict:
         """转换为可直接写入 Parquet/DuckDB 的扁平字典（枚举转为其字符串值）。"""
         d = asdict(self)
+        for field_name in (
+            "event_time", "exchange_time", "received_at", "available_at", "ingested_at",
+        ):
+            d[field_name] = to_naive_utc(d[field_name])
         d["asset_class"] = self.asset_class.value
         d["quality_flag"] = self.quality_flag.value
         return d
@@ -81,6 +100,10 @@
 
     def to_record(self) -> dict:
         d = asdict(self)
+        for field_name in (
+            "event_time", "exchange_time", "received_at", "available_at", "ingested_at",
+        ):
+            d[field_name] = to_naive_utc(d[field_name])
         d["asset_class"] = self.asset_class.value
         d["metric_type"] = self.metric_type.value
         d["quality_flag"] = self.quality_flag.value
```

```diff
--- a/src/storage/layered_storage.py (修复前)
+++ b/src/storage/layered_storage.py (修复后)
@@ -22,7 +22,7 @@
 import pyarrow as pa
 import pyarrow.parquet as pq
 
-from common.schema import CryptoDerivative, CryptoOhlcv1m
+from common.schema import CryptoDerivative, CryptoOhlcv1m, to_naive_utc
 
 DEFAULT_DATA_ROOT = "data"
@@ -97,16 +97,14 @@
         clean_glob = os.path.join(
             self._data_root, "clean", "crypto_ohlcv_1m", f"symbol={symbol}", "date=*", "part.parquet"
         )
         con = duckdb.connect()
         if as_of is not None:
-            cutoff_iso = as_of.astimezone(timezone.utc).isoformat()
+            # 用参数绑定传递截止时间，避免手工拼接的时间字符串字面量在
+            # TIMESTAMP / TIMESTAMPTZ 类型推断上与 Parquet 实际列类型不一致。
+            # 存储层内部约定：Parquet 里的时间列是不带时区的裸 UTC 数值
+            # （见 common.schema.to_naive_utc），这里把 as_of 转换成同样的
+            # 形式再比较，两边类型完全一致，不存在时区类型不匹配的问题。
+            cutoff = to_naive_utc(as_of)
             query = f"""
                 SELECT * FROM read_parquet('{clean_glob}')
-                WHERE available_at <= TIMESTAMP '{cutoff_iso}'
+                WHERE available_at <= ?
                 ORDER BY event_time
             """
+            return con.execute(query, [cutoff])
-        else:
+        else:
             query = f"SELECT * FROM read_parquet('{clean_glob}') ORDER BY event_time"
         return con.execute(query)
```

## 对应的 commit hash

本次修复已合并在仓库唯一的 commit 里：

```
aba2184ac60774b133f23b2b54e0959dd14b0619
```

## 验证方式（详见 REVIEW_NOTES.md b 节）

- 修复前：在用户 Windows 机器真实环境跑 `pytest tests/ -v`，结果 `38 passed, 1 failed`，
  失败的是 `tests/test_storage_layered.py::TestQueryWithAsOfFilter::test_as_of_filter_excludes_future_available_at`。
- 修复后：同一台机器重新跑同一条命令，结果 `39 passed, 0 failed`。
- 该测试文件本身在整个过程中未被修改过——不是为了"证明修复"而事后补写的测试，是 Phase 1 开发时就已经写好、随 Phase 1 代码一起同步执行时意外跑出了这个真实 bug。
