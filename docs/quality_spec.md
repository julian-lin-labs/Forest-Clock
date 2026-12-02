# 数据质量检查规范（Quality Spec）

- **版本：** Phase 1 修复版（随 fix/phase1-review 分支创建）
- **目的：** 统一定义数据质量问题的三类处理方式、各判定阈值的含义与配置方式。

## 1. 异常处理三类

### 1.1 隔离，不进 Clean

物理上不可能的 OHLC 组合，由 `validate_ohlc_integrity()` 识别（`src/quality/checks.py`）：

- 最高价低于开盘价或收盘价（`high < open` 或 `high < close`）
- 最低价高于开盘价或收盘价（`low > open` 或 `low > close`）
- 任一价格不大于 0（`open/high/low/close <= 0`）
- 成交量为负（`volume < 0`）

这些记录会被写入 `data/quarantine/crypto_ohlcv_1m/symbol=<symbol>/date=<date>/part.parquet`，
不参与后续任何打标或统计，也绝不进入 Clean 层。隔离发生的数量与原因记入质量检查摘要
与运行日志（`logger.warning`）。

### 1.2 打标保留，进 Clean

以下问题的记录仍然进入 Clean 层，但 `quality_flag` 字段必须真实反映问题，
不能只停留在命令行摘要里：

| quality_flag | 触发条件 | 检测函数 |
|---|---|---|
| `extreme_move` → 落盘为 `suspect_outlier` | 相邻K线收盘价变动超过阈值 | `check_extreme_moves` |
| `volume_outlier` → 落盘为 `suspect_outlier` | 成交量超过中位数倍数阈值 | `check_volume_outliers` |
| `revised` | 同一 (symbol, event_time) 重复采集后数值发生变化 | `check_revised_values` |
| `backfilled` | 历史批量回补得到的记录 | `src/ingest/backfill.py` 直接标记 |
| `duplicate_resolved` | 同一 event_time 出现多次，去重后保留的那条 | `check_duplicates` + 物化逻辑 |

打标的真实落盘由 `src/storage/layered_storage.py` 的 `ingest_with_quality_pipeline()`
完成：整日分区质量检查之后，调用 `apply_quality_flags()` 把结果写回已物化的 Clean 记录，
再原子写回 Parquet 文件，而不是只打印摘要。

### 1.3 不打标（摘要计数）

- **`out_of_order`**（乱序）：排序后处理，不改变任何记录的 `quality_flag`，只在
  质量摘要里计数。`apply_quality_flags()` 对这类问题显式地"什么都不做"，但这个
  "不做"本身是一个被确认过的分支，不是被遗漏的情况。
- **`missing_gap`**（缺口）：是区间性问题，不对应单条记录，没有单条记录可打标。
  列入质量摘要，并应写出缺口清单文件（起止时间、缺失数量）供后续补数使用。

## 2. 阈值含义与配置

阈值定义在 `configs/quality_thresholds.yaml`，按 symbol 配置，未配置时回退到
`default` 段，`default` 段也缺失的字段回退到代码内置默认值
（`src/quality/checks.py` 的 `QualityThresholds` dataclass）。

| 字段 | 含义 | 默认值 |
|---|---|---|
| `extreme_move_threshold` | 相邻两根K线收盘价变动幅度超过此比例，标记为极端跳变 | 0.20（20%） |
| `volume_outlier_multiplier` | 成交量超过近期中位数的此倍数，标记为成交量异常 | 10.0 |
| `expected_interval_minutes` | 预期K线间隔（分钟），超过此间隔视为缺口 | 1 |

`run_quality_checks()` 和 `run_quality_checks_on_partition()` 都接受
`QualityThresholds` 参数，调用方（`run_ingest.py`）通过 `load_quality_thresholds(symbol)`
按 symbol 加载对应配置后传入，不再使用硬编码的全局常量。

## 3. 质量检查的执行范围

质量检查必须针对"整日分区"运行（`run_quality_checks_on_partition()`），
而不是只检查本次新拉的批次。原因：如果只看本次新批次，批次边界恰好跨越
一个真实缺口时，这个缺口会因为"批次内部是连续的"而被漏判——必须把整日
已物化的 Clean 数据读出来，再做一次完整的时间序列检查，才能发现跨批次的
缺口与乱序。

## 4. 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| Phase 1 fix review | 2026-12-02 | 初版：定义三类异常处理方式、阈值配置方式、整日分区检查要求 |
