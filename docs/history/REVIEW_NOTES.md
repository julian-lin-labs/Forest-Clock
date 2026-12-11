# REVIEW_NOTES.md —— Phase 0+1 时间正确性与质量逻辑说明（供 Claude 审阅）

- **版本：** 基线 0.0 / Phase 1
- **撰写人：** AWS Quick（主力代码编写者）
- **用途：** 逐条回答本次安全/正确性审阅提出的 5 个问题，所有回答均附代码位置，可直接对照源码核对。

---

## a) available_at 在实时采集和历史回补两种情况下分别怎么取值？回补进来的数据是否会把 received_at 或 ingested_at 当成 available_at？

**实时采集**（`src/ingest/klines.py` 的 `parse_kline_row`）：

```python
available_at = max(event_time, received_at)
```

- `event_time` = K 线收盘时间（从 Binance 返回的 `closeTime` 字段换算）。
- `received_at` = 本地采集进程实际收到该 HTTP 响应的时间。
- 取两者较大值：正常情况下 `received_at` 略晚于 `event_time`（网络延迟），所以 `available_at` 通常等于 `received_at`；但如果本地时钟与交易所时钟有偏差导致 `received_at` 反而早于 `event_time`，则保底用 `event_time`，不会让 `available_at` 早于数据本身的业务时间。

代码位置：`src/ingest/klines.py` 第 68-70 行附近（`parse_kline_row` 函数内）。

**历史回补**（`src/ingest/backfill.py` 的 `_parse_daily_archive`）：

```python
available_at=event_time,  # 历史回补：用 event_time，见模块文档
...
received_at=received_at,  # 本次回补操作实际发生的时间，仅用于审计追溯
...
quality_flag=QualityFlag.BACKFILLED,
```

- **`available_at` 直接取 `event_time`**，不是 `received_at`，也不是 `ingested_at`。
- 理由：历史回补的数据在"当时"（即 K 线收盘那一刻）理论上就已经是公开可查的市场数据，它现在才被我们下载到本地，只是我们自己的采集动作发生得晚，不代表这份数据在历史上不存在。如果误用 `received_at`/`ingested_at` 作为 `available_at`，会导致同一根历史 K 线在不同回补时间点跑出的回测结果不一致（今天回补和明天回补会得到不同的 `available_at`，这本身就是一种数据不一致，而非对错问题，但更严重的是它会让"什么时候能看到这根K线"这件事变得依赖"我们什么时候跑了回补脚本"，这是错误的语义）。
- **因此：回补数据不会把 `received_at` 或 `ingested_at` 当成 `available_at`**；这两个字段在回补记录里仍然被保留（分别代表"本次回补发生的时间"和"本次写入存储层的时间"），但只用于审计追溯，不参与 Point-in-Time 过滤判断。
- 配套标记：回补记录的 `quality_flag` 固定为 `BACKFILLED`，下游可以据此识别"这条数据是回补来的，其 `received_at`/`ingested_at` 不代表真实的历史采集延迟特征"。

代码位置：`src/ingest/backfill.py` 第 90-108 行附近（`_parse_daily_archive` 函数内）。

**潜在风险（已知，未隐藏）：** 如果某条历史数据在 Binance Data Vision 归档发布之前就已被篡改或存在错误，`available_at = event_time` 的假设就不完全成立（现实中确实存在数据源事后纠正历史数据的情况）。目前没有机制检测"这条历史数据是否被源头事后修改过"，这是一个已知局限，建议记录到 `docs/backlog.md`（本次未处理，不在 Phase 1 范围内）。

---

## b) PIT 之前的 bug 具体是什么？请给出一个测试，证明它在修复前的代码上会失败、修复后通过；写明你是怎么验证的。

**Bug 描述：**

`src/storage/layered_storage.py` 的 `StorageLayer.query_clean_ohlcv(symbol, as_of=...)` 方法，在 `as_of` 不为 `None` 时，原实现用字符串拼接的方式构造 SQL：

```python
# 修复前（有问题的版本）
cutoff_iso = as_of.astimezone(timezone.utc).isoformat()
query = f"""
    SELECT * FROM read_parquet('{clean_glob}')
    WHERE available_at <= TIMESTAMP '{cutoff_iso}'
    ORDER BY event_time
"""
```

`isoformat()` 对带时区的 `datetime` 会生成形如 `2026-12-01T00:02:00+00:00` 的字符串。把它拼进 `TIMESTAMP '...'` 字面量后，DuckDB 对这个字面量的类型推断、以及它与 Parquet 文件中实际存储的时间列类型（该列由 pyarrow 从 Python 带时区 `datetime` 转换而来，产生的是 `timestamp[us, tz=UTC]` 类型）之间的隐式比较，出现了类型不匹配——比较没有报错，但所有行的 `available_at <= TIMESTAMP '...'` 条件都判定为假，导致查询**静默返回空结果**（而不是报错，这是最隐蔽、最危险的一类 bug：使用方很容易误以为"这个时间点没有数据"而不是"查询本身坏了"）。

**修复方式：**

1. 在 `src/common/schema.py` 新增 `to_naive_utc()` 函数，把任意带时区的 `datetime` 统一换算为 UTC 数值后再去掉 `tzinfo`（变成"裸"`datetime`，但数值已经是 UTC）。
2. `CryptoOhlcv1m.to_record()` / `CryptoDerivative.to_record()` 在把记录转换为可写入 Parquet 的字典时，对全部时间字段调用 `to_naive_utc()`，确保写入 Parquet 的时间列从一开始就是不带时区标记的裸 UTC 值（避免 pyarrow 产生 `timestamp[tz=UTC]` 类型）。
3. `query_clean_ohlcv` 里同样对传入的 `as_of` 调用 `to_naive_utc()`，再通过 DuckDB 的参数绑定（`WHERE available_at <= ?`，`con.execute(query, [cutoff])`）传入，而不是手工拼接字符串字面量。这样两边比较的是同一种类型（裸 UTC `datetime` vs 裸 UTC timestamp 列），不存在类型推断歧义。

**验证方法（如何证明"修复前失败、修复后通过"）：**

测试用例：`tests/test_storage_layered.py::TestQueryWithAsOfFilter::test_as_of_filter_excludes_future_available_at`

这个测试本身在整个修复过程中**没有改动过一个字符**——它是在发现 bug 之前就已经写好的（Phase 1 测试套件的一部分），bug 是通过真实运行这个已有测试发现的，不是事后为了"证明修复"而补写的后验测试。验证时间线：

1. 第一次把 Phase 1 代码同步到用户的 Windows 机器并运行 `pytest tests/ -v`（真实环境，Python 3.12.10，真实 DuckDB/pyarrow），结果：**38 passed, 1 failed**，失败的正是这个测试，报错为：
   ```
   assert len(result) == 3
   E   assert 0 == 3
   E    +  where 0 = len(Empty DataFrame ...)
   ```
   即预期应返回 3 行（`event_time` 在 00:00/00:01/00:02 分钟、`available_at <= 00:02:00` 的记录），实际返回 0 行——证实了上述"静默返回空结果"的 bug。
2. 定位到 `query_clean_ohlcv` 的时区类型问题后，按上述三步修复 `src/common/schema.py` 和 `src/storage/layered_storage.py`（只改了这两个文件，未改动任何测试代码）。
3. 把修复后的两个文件重新同步到同一台 Windows 机器，重新运行同一条 `pytest tests/ -v` 命令，结果：**39 passed, 0 failed**，该测试变为 PASSED。

这个验证不是在我自己的沙箱环境里做的模拟测试——我的沙箱环境本身因为依赖限制无法直接运行 `pyarrow`/`duckdb`（它们的底层 C 扩展依赖在我的执行环境里被禁用），所以"修复前失败、修复后通过"这两次真实运行，都是在用户实际的 Windows 机器上、用真实的虚拟环境和真实的 pytest 完成的，不是我单方面的说辞。我自己能做的验证是：在我的环境里对 `to_naive_utc()` 等纯逻辑函数单独跑了手工断言（不涉及 pyarrow/duckdb），确认了时区转换逻辑本身正确，但最终"整个查询链路确实修好了"这个结论，是以上面两次真实 pytest 运行的输出为准。

---

## c) 质量检查的阈值（跳变、成交量异常、缺失等）：具体数值、写在哪里、可否配置、是否按资产区分。

全部阈值定义在 `src/quality/checks.py` 文件顶部，作为模块级常量：

| 阈值名 | 当前值 | 含义 |
|---|---|---|
| `DEFAULT_EXTREME_MOVE_THRESHOLD` | `0.20`（20%） | 相邻两根 K 线收盘价变动幅度超过此比例，标记为"极端跳变" |
| `DEFAULT_VOLUME_OUTLIER_MULTIPLIER` | `10.0` | 成交量超过近期中位数的此倍数，标记为"成交量异常" |
| 缺失 K 线判定 | 无独立阈值常量，用 `expected_interval` 参数（默认 `timedelta(minutes=1)`） | 相邻两条记录时间间隔超过这个值即视为有缺口 |

**是否可配置：** 可以。`check_extreme_moves(records, threshold=...)`、`check_volume_outliers(records, multiplier=...)`、`check_missing_bars(records, expected_interval=...)` 这三个函数都接受对应参数覆盖默认值；但 `run_quality_checks()`（对外统一入口，`src/run_ingest.py` 调用的就是这个）目前**没有把这些参数再往外暴露**，调用时只能用默认值，没有从配置文件（如 `configs/`）读取的机制。

**是否按资产区分：** 目前**不区分**。同一套阈值（20% 跳变、10倍成交量）不管是 BTCUSDT 还是 ETHUSDT 都一样。这是一个已知的简化：BTC 和 ETH 的正常波动率、正常成交量量级其实不同，一刀切的阈值可能在某个资产上过于敏感或过于宽松。Phase 1 范围内没有做按资产区分的阈值，也没有写入 `docs/cost_spec.md` 或任何配置文件里——阈值目前是纯代码常量，这点与 `docs/cost_spec.md` 里"先写规范不写实现"的精神不完全一致（这里是反过来，先写了实现但没有同步补规范文档）。**这是本次打包过程中发现的一个真实问题，如实记录，不在本次修复**：建议后续把这些阈值迁移到 `configs/quality_thresholds.yaml`（或类似配置文件）并按 `asset_class`/`symbol` 分别配置，同时在 `docs/data_dictionary.md` 或新增的 `docs/quality_spec.md` 里写明。

对应单元测试：`tests/test_quality_checks.py`，覆盖以下用例（均为构造数据、非真实网络数据）：
- `TestCheckMissingBars`：缺口检测（人为跳过第 2 分钟）与无缺口场景
- `TestCheckDuplicates`：重复 `event_time` 检测
- `TestCheckOutOfOrder`：乱序检测
- `TestCheckExtremeMoves`：20% 跳变检测与正常波动不误报
- `TestCheckVolumeOutliers`：10倍成交量异常检测
- `TestRunQualityChecksIntegration`：缺口+重复组合场景
- `TestApplyQualityFlags`：问题记录的 `quality_flag` 正确回写

---

## d) 质量检查失败的数据会不会进入 Clean 层？列出代码位置。

**如实回答：会。这是当前实现的一个真实缺口，不是设计意图，这里明确指出。**

代码位置：`src/run_ingest.py` 的 `run_live_ingest()` 函数（`run_backfill()` 同样的问题）：

```python
storage.write_raw_ohlcv(records)

# 对涉及到的每个日期分区做 Raw -> Clean 物化
dates = sorted({r.event_time.astimezone(timezone.utc).date().isoformat() for r in records})
total_clean_rows = 0
for date_str in dates:
    total_clean_rows += storage.materialize_clean_ohlcv(symbol, date_str)   # <-- 物化先发生

summary = run_quality_checks(symbol, records)   # <-- 质量检查后发生，且只检查了 Raw 层传入的 records
print_cli_summary(summary)
```

执行顺序是：**先把数据物化进 Clean 层，再跑质量检查**。质量检查的结果只打印到命令行摘要，**没有**：
1. 阻止任何记录进入 Clean 层（即便检测到极端跳变、成交量异常，这些记录依然会在 Clean 层里）；
2. 调用 `apply_quality_flags()` 把检测到的问题写回记录的 `quality_flag` 字段并重新写入存储（`apply_quality_flags` 函数在 `src/quality/checks.py` 里已经实现并有对应单元测试，但 `run_ingest.py` 没有调用它）。

**唯一的例外**是重复数据：`materialize_clean_ohlcv()` 内部的 DuckDB 去重逻辑（以 `event_time` 为主键，保留 `ingested_at` 最新的一条）会在物化阶段就把真正的重复行丢弃，所以"重复"这一类问题不会以多行的形式进入 Clean 层——但这个去重发生在 `storage` 模块内部，和 `quality` 模块的 `check_duplicates()` 检测是两套独立逻辑，彼此没有调用关系，只是刚好都能处理重复问题。

**影响：** 极端跳变、成交量异常这两类问题目前只是"被发现并打印出来"，不会阻止数据进入 Clean 层，也不会让 Clean 层里的记录带上 `SUSPECT_OUTLIER` 标记（`quality_flag` 在 Clean 层里保持原样，通常是 `OK` 或 `BACKFILLED`）。这意味着如果下游（未来的策略/回测模块）想通过查询 `quality_flag = 'suspect_outlier'` 来排除可疑数据，目前这样是查不到的，因为这个标记从未被写回存储。

**这是本次审计发现的问题，建议后续修复方向**（本次未修复，按任务要求只记录）：在 `run_ingest.py` 里调整顺序为"质量检查 → `apply_quality_flags()` 得到更新后的记录 → 再用更新后的记录物化进 Clean 层"，而不是现在的"先物化、再检查、检查结果只打印不回写"。

---

## e) 网络异常或中断时，不完整的批次如何处理（丢弃、标记还是写入）？

分两种情况，处理方式不同：

**情况 1：单次 HTTP 请求失败（限频/超时/连接错误）**——`src/ingest/binance_client.py` 的 `BinancePublicClient._get_with_retry()`：
- 这类失败在**到达业务层之前**就被客户端自己处理：触发限频（HTTP 429/418）会按 `Retry-After` 建议等待后重试；其他错误（超时、连接错误、5xx）按指数退避重试，重试次数由 `RetryConfig.max_retries`（默认 5 次）控制。
- 重试全部耗尽后，抛出 `BinancePublicAPIError` 异常，**向上层传播，不会静默返回部分数据或空数据**。调用方（`KlineIngestor.fetch_klines()` 等）目前没有 `try/except` 包裹这个调用，所以异常会继续往上传播到 `run_ingest.py` 的 `main()`，最终让整个脚本以非零退出码结束（当前没有在 `run_ingest.py` 里加 `try/except` 做"优雅降级"，这意味着一次网络异常会让当次 `run_ingest.py` 整次调用直接失败退出，不会产生"写入了一半的不完整批次"——因为失败发生在拿到数据之前，根本没有数据可写）。

**情况 2：`fetch_klines_range()` 分页过程中，中间某一页成功、后面某一页失败**——`src/ingest/klines.py`：
- 当前实现里，`fetch_klines_range()` 内部循环调用 `fetch_klines()`，如果中途某一页抛出异常（重试耗尽后），这个异常会直接从 `fetch_klines_range()` 里抛出，**之前几页已经拉取到的 `all_records` 会随着函数调用栈的异常传播而丢失（不会被返回，也不会被部分写入存储）**。也就是说，当前实现对"分页过程中途失败"采取的是**整体丢弃**策略，不是"把已成功的部分先写入、标记缺口、下次续传"。
- 这是一个真实的不完整批次处理缺口：基线要求"支持断线或超时重试"，当前重试是做了（在单次请求级别），但**没有实现"分页级别的断点续传"**——也就是说如果拉取 7 天历史数据，第 5 天失败，前 4 天已经拿到的数据目前会跟着这次调用一起报错丢失，而不是先保留前 4 天的数据再报告第 5 天失败。
- 这个问题在 `HistoricalBackfiller.fetch_range()`（历史回补，`src/ingest/backfill.py`）里**处理得更好**：单日下载失败会被 `except BackfillDownloadError: pass` 捕获并跳过，不中断整体流程，已成功下载的其他日期数据会正常保留在返回结果里；缺失的日期由上层数据质量检查（`check_missing_bars`）事后发现。**这是两个采集路径（实时分页 vs 历史回补）处理网络中断的方式不一致**，历史回补这边更健壮。

**总结表：**

| 场景 | 当前处理方式 | 代码位置 |
|---|---|---|
| 单次请求限频/超时/连接错误 | 客户端内部指数退避重试，耗尽后向上抛异常，不返回部分数据 | `src/ingest/binance_client.py` |
| 实时 K 线分页中途失败 | **整体丢弃**：已拉取的其他页数据连同异常一起从函数调用栈中丢失，不写入、不标记 | `src/ingest/klines.py::fetch_klines_range` |
| 历史回补单日下载失败 | **跳过该日，不中断整体**：已成功的其他日期正常返回，失败的日期靠质量检查事后发现缺口 | `src/ingest/backfill.py::fetch_range` |
| 存储层写入异常（磁盘错误等） | 未做特殊处理，`pyarrow.parquet.write_table` 抛出的异常会直接向上传播，不吞异常、不生成部分文件的静默失败 | `src/storage/layered_storage.py` |

**建议（本次未实施，记录供后续参考）：** 把 `fetch_klines_range()` 改造成与 `HistoricalBackfiller.fetch_range()` 一致的"单页失败不中断整体"模式，并让 `run_ingest.py` 在采集失败时也能把已成功部分先落盘，而不是整次调用全部失败退出。

---

## 附：本说明文档未覆盖、但审计时应知悉的其他已知限界

- 质量检查阈值不区分资产类别（见 c 节）。
- 质量检查结果未回写 `quality_flag`、未阻止数据进入 Clean 层（见 d 节）。
- 实时采集分页中途失败会整体丢弃已拉取数据（见 e 节）。
- `crypto_derivatives` 表的未平仓量（OI）历史只能拉取 Binance 公开接口支持的最近 30 天数据，没有更早期历史的官方批量回补渠道（见 `src/ingest/derivatives.py` 的 `fetch_open_interest_hist` 文档字符串）。
- 资金费率/未平仓量数据在币安实际上属于"合约（Futures）"产品，而基线 Phase 1 范围明确写的是"现货 BTCUSDT/ETHUSDT"；这两者在币安是不同的产品线（现货没有资金费率概念）。目前代码里对这一点只在注释中提及，没有在 `docs/data_dictionary.md` 里特别澄清"衍生品数据的 symbol 在语义上对应的是合约产品而非现货"，这里一并指出供审阅判断是否需要补充说明。
