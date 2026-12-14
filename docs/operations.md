# 运维说明：日志与服务

## 日志轮转（阶段 2 子项 3 交付）

线上服务以裸 `python3 dashboard_server.py --port 8765` 运行（`ps` 可见），无 systemd unit、无 `/etc/logrotate.d/tradingbox`，日志原先只写 stdout。

子项 3 交付时补最小轮转，不引入新依赖：

- `dashboard_server.py main()` 初始化 `logging.handlers.RotatingFileHandler`，落文件 `<dash_dir>/dashboard.log`（默认 `<仓库>/data/dashboard/dashboard.log`）。
- 单文件上限：5 MB；保留份数：3 份（`dashboard.log.1/2/3`，自动滚动）。
- stdout 保持兼容，`log()` 继续向控制台输出；文件日志与控制台并行。
- systemd 托管见下方 2.5（阶段 5 子项 1）：仓库模板 `deploy/forest-clock-dashboard.service` 与代码内 `--install-service` 同口径生成。

配置项均为代码内写死常量，不读环境变量（保持最小改动）；如需调整上限/保留份数，修改 `dashboard_server.py` 中 `RotatingFileHandler` 的 `maxBytes` / `backupCount` 后重启。

## 与子项 1 的关系

子项 1（可观测与断流告警）已通过：私有仓 `64a6508`、公开仓 `Forest-Clock main 64a6508`，全量 228 passed、selftest 47/47 exit 0。公开仓同步与日志轮转随子项 3 一并交付。

---

## 子项 4：最小样本数据 / 一键短区间回补、数据库结构版本、备份恢复

### 1. 一键短区间回补（最小样本数据）

```bash
# 一键回补最近 7 天 BTCUSDT K线 + 资金费率（阶段 2 总验收「全新环境 10 分钟采 7 天」）
PYTHONPATH=src .venv/bin/python -m run_ingest \
  --symbol BTCUSDT --mode sample --sample-days 7 --data-root data

# 同样支持 ETHUSDT；--sample-days 可调整天数（默认 7）
PYTHONPATH=src .venv/bin/python -m run_ingest \
  --symbol ETHUSDT --mode sample --sample-days 7 --data-root data
```

`--mode sample` 内部依次调用 `run_backfill`（K线，走完整质量流水线 Raw→Clean）与 `run_derivatives`（资金费率，Raw 层），不新增业务逻辑。精确区间仍用 `--mode backfill --start --end`。

日期口径（打回项 2）：`--mode sample` 以**昨日（UTC）为最后一个完整日**，区间恰好 `--sample-days` 个日历日、**不含今日**——今日每日归档尚不存在，纳入必然产生一个 failed_day。`run_backfill` 在 `failed_days` 非空时退出码为 1（不因 records 非空而掩盖失败），`run_sample` 传递任一阶段非 0 退出码。

### 2. 数据库结构版本（dashboard_server SQLite）

- `dashboard_server.py` 定义 `SCHEMA_VERSION = 2`（结构变更时 +1；v2 = 阶段 4 子项 1 新增 `alert_events` 事件表）。
- `DB.__init__` 打开库时校验 `PRAGMA user_version`：
  - 版本 > 当前代码（来自未来版本）→ 报错拒绝启动；
  - 版本 < 当前代码（旧库）→ 写入当前 `SCHEMA_VERSION`（本阶段无破坏性迁移，仅记录版本）。
- 读取方式：`db.schema_version` 属性。
- 备份恢复时若恢复到更高版本的备份而代码是旧版本，会在启动时被该检查拦下，避免用旧代码跑新结构。

### 2.1 告警事件历史（alert_events，阶段 4 子项 1）

- 每次告警触发（急涨急跌含关注股票、回撤、整数关口、新闻、巨鲸、链上）落一行
  `alert_events`：`ts`（触发时刻 ms）、`type`、`key`、`direction`（1/-1/0/未知为 NULL）、
  `symbol`、`price`（触发价，无价格的事件为 NULL）、`summary`（文案首行摘要，截断 200 字）、
  `channels`（通道入队/尝试结果，如 `telegram:queued,email:suppressed_dnd`；异步发送的
  最终送达仍以 Notifier 的 last_ok/last_err 为准）。
- 旧 `alerts` 表保留原用途（新闻去重账本：key→最后登记时间），不迁移、不删除；
  整点摘要（digest）是例行推送、不记事件表。
- 保留期与清理：默认保留 **90 天**（`TB_ALERT_EVENT_RETENTION_DAYS` 可调）；服务启动时
  强制清理一次，运行中在下一条告警落盘时至多每 24 小时再清理一次
  （`DB.prune_alert_events`）。本子项上线前的历史事件无法回溯（旧表没有事件级数据）。
- 查询示例：`SELECT type, COUNT(*), MIN(ts), MAX(ts) FROM alert_events GROUP BY type;`

### 2.2 告警中心门控（阶段 4 子项 2）

- 控制状态：`data/dashboard/alert_controls.json`，按中心键
  `{type}:{key}[:{direction}]` 存 `ack_ts` / `snooze_until`（操作员经
  `/api/alerts/ack|snooze|clear` 写入，参数 `type` 须为六类之一，
  `key` 非空且 ≤128 字符，snooze 分钟数钳制 1–1440）。
- 门控语义（同 key 同方向）：ack 后 `ALERT_ACK_WINDOW_SEC`（默认 3600s）内、
  snooze 到期前，普通事件不再推送，但**仍落盘**（`channels` 含
  `importance:*;suppressed:ack|snooze`），历史完整可回放核对。
- 重要性分级（critical 绕过 ack、snooze 与冷却，仅本簇首次推送、防刷屏）：
  急涨急跌 `|ret|≥2×阈值`、回撤 `≤−2×DIP_PCT`、新闻 `|impact|≥50`、
  巨鲸 `|delta_usd|≥250,000`、链上 `|usd_at|≥100,000`；关口事件恒为普通级。
- 列表接口：`GET /api/alerts?limit=50&type=fast_move` 返回事件并标注
  `importance` / `suppressed` / 当前 `acked` / `snoozed` 状态。
- 回放证据：`scripts/replay_alert_center.py` 用真实 1m 价格生成触发流，
  对比旧冷却与新门控的推送数/重复占比/重要簇覆盖，报告入
  `experiments/*stage4_alert_replay*`。

### 2.3 账户风险面板（阶段 4 子项 4，只读）

- 接口 `GET /api/risk`（`Engine.risk_panel`），看板持仓页「账户风险」卡消费。
- 聚合两条腿：策略模拟仓（4 笔内存仓位：名义=qty×现价、保证金按全额
  名义计、浮盈、止损距离；长线无止损为 null）与手动账户
  （`my_positions.json` 的 spot/futures：合约保证金、强平距离——逐仓
  近似 `entry×(1∓1/lev)`，不含维持保证金率）；模拟仓无真实爆仓，
  止损距离指模拟止损价距离，口径在响应 `note` 明示。
- 资金费：当前费率走 Binance `premiumIndex` 公开只读接口（60s 缓存、
  失败回退过期值或 null），预估支出 = 方向 × 名义 × 费率（正=支出、负=收入），
  汇总 `funding_est_8h_total` 为下一结算周期口径。
- 新鲜度：响应用 `as_of`（组装时刻）+ `stale`（`status.last_cycle`
  距今 >2×`CYCLE_SEC` 或无周期记录时为 true）+ `sources` 逐项刷新频率标注；
  前端以红/绿徽章展示。本面板只读，不下任何单。

### 2.4 移动端告警视图（阶段 4 子项 5）

- 新增「告警」页签（桌面顶栏 + ≤820px 底部导航共用 `VIEWS`），手机上一步可达，
  不依赖原始日志/源健康浮层：依次为健康状态（`/api/health` 逐源状态与
  异常计数）、告警列表（`/api/alerts` 最近 30 条，含重要性/抑制/已确认/
  静默标注）与风险摘要（`/api/risk` 精简版）。
- 一键操作：每条告警卡带「✓ 确认」「🔕 静默60分」大触控按钮，确
  认/静默中额外给「恢复推送」，分别调 `/api/alerts/ack|snooze|clear`
  （子项 2 门控语义；操作员在任何端点的改动对全端一致）。
- 性能：健康/告警/风险三接口仅在告警视图激活时拉取，轮询节流 15s
  （手动「⟳ 刷新」强制拉取），不拖慢行情页 2s 主轮询。
- 可访问性：按钮点击区 ≥44px、关键按钮带 `aria-label`、
  `:focus-visible` 焦点环、`prefers-reduced-motion` 时关动效；
  列表正文 ≥13px，状态同时用颜色与文字双通道（不只靠颜色）。
- 并入修复（julian 实测存量 bug）：巨鲸列表 `edLabel` 未定义变量导致
  `renderWhaleList` 渲染中断（自阶段 1 拆分即存在），改为
  `S.whaleEditLabel`；回归防线在 `tests/test_frontend_regression.py`
  （裸引用断言 + 比较操作数声明检查 + Node 运行时冒烟真实执行渲染函数）。
- 备注简化（排队项）：去掉「改备注」按钮与备注编辑逻辑（`whaleEditLabel` 全清，门槛编辑保留）；标签在数据源头统一去尾部括号后缀（「巨鲸3号(NMTD)」→「巨鲸3号」），推送与看板一致。

### 2.5 systemd 托管与开机自启（阶段 5 子项 1）

- 仓库模板为 `deploy/forest-clock-dashboard.service`（`__REPO__` 由安装脚本渲染为实际仓库路径）；`dashboard_server.py --install-service` 的 `_service_unit_text()` 与模板同口径（测试锁定关键行同步，包括 `Restart=always`、`RestartSec=5`、journal 输出与两个 optional `EnvironmentFile`）。
- 安装：`bash deploy/install-systemd.sh`（幂等：备份旧单元为 `.bak.<时间戳>`、缺失时从 `deploy/dashboard.env.example` 生成权限 600 的 `~/.config/forest-clock/dashboard.env`、`daemon-reload`、`enable`、`restart`，并轮询 `/api/health` 最多 60s；`--dry-run` 只渲染单元不写盘）。密钥与巨鲸/邮件等机器配置只放 EnvironmentFile（`dashboard.env` 与既有 `hermes-mail.env`），不进仓库；本机由旧单元内联 `Environment=` 一次性迁移到 EnvironmentFile（600），迁移前后以 `/api/state` 的巨鲸地址与邮件状态核对。
- 日志：`StandardOutput/Error=journal`（`journalctl --user -u forest-clock-dashboard`）与应用文件日志 `data/dashboard/dashboard.log`（5MB×3 轮转）并行。
- 验收/回滚：杀主进程自动拉起可用 `systemctl --user show forest-clock-dashboard -p MainPID` 取 PID 后 `kill -9 <PID>`，等待 `RestartSec` 后核对新 PID 与 `/api/health`；重启不重复推送沿用 DB 去重账本（alerts/alert_events）。回滚可用备份单元覆盖后 `daemon-reload && restart`，或代码的 `--uninstall-service`（会删当前单元，故优先用备份）。
- 开机未登录即启动需 `loginctl enable-linger $USER`（用户服务默认登录后启动）；可用 `loginctl show-user $USER -p Linger` 核验是否为 `Linger=yes`。
- Docker 为可选路径（不强制迁移）：`docker-compose.yml` 仅绑 `127.0.0.1:8765`、挂载 `./data/dashboard:/app/data/dashboard`、env_file 可选；构建/运行命令为 `docker compose build && docker compose up -d`。镜像与 systemd 路径共用同一数据目录格式，密钥仍走宿主 env 文件。

### 2.6 可配置标的（阶段 5 子项 2）

- 环境变量 `TB_SYMBOLS`（逗号分隔 `*USDT` 现货标的，缺省 `BTCUSDT,ETHUSDT`）在启动时解析为 `SYMBOLS/NAMES/SHORT/KEYS/SYM` 并驱动行情轮询、预测模型、模拟仓位、告警、历史查询与看板（前端从 `/api/state.config.symbols` 动态构建标的切换与短名映射，历史图颜色带回退色板）。新增标的只需改此配置并重启服务，不改代码。
- 告警阈值：BTC/ETH 沿用既有值，其余标的取 `TB_ALERT_<短名>`（如 `TB_ALERT_SOL=1.2`），缺省 1.5%；告警中心/事件落盘按通用 key（`{sym}:{direction}`）自动适配。
- 校准与反馈：`/api/calibration` 与阶段 3 反馈报告按全部 live 已结算记录统计（冻结映射点仍为 BTC/ETH 时期导出，新增标的样本不足时不单独拆分，状态接口可见总样本）；反馈脚本的 `symbol_of` 已泛化为 `短名_周期→短名USDT`。
- 手动账户仅接受已配置标的短名（`account_trade` 与前端表单同口径），`compute_accounts` 接受合法短名持仓并跳过非法符号。

### 2.7 美股基本面快照（阶段 5 子项 3）

- 数据源 `src/ui/fundamentals.py`：SEC EDGAR `company_tickers.json` 映射代码→CIK，再拉 `companyfacts` 的 us-gaap/dei 事实（公开接口、无需密钥；User-Agent 可经 `TB_SEC_USER_AGENT` 覆盖）。Yahoo `quoteSummary` 需 crumb（实测 401），不采用、不编造。
- 字段口径：年报营收/净利润/经营现金流/摊薄 EPS 取最近一份 10-K（按 filed 选最新）；最近一季为 10-Q 年初至今(YTD)累计相减得到的单季值（`basis=single_quarter_ytd_diff`，`ytd_value` 备查；Q1 无前值时即单季），营收单季 ≤0 弃用并留痕——不得把 YTD 累计直接标成单季。
- 接口 `GET /api/stocks/fundamentals?symbol=`（必须在关注列表）经 `Engine.stock_fundamentals`，6h 内存缓存，响应带 `fetched_at/as_of/stale` 与来源；看板股票页图表下方 `#fundbox` 展示（前端 5min 缓存、切代码即拉取）。只读不进决策。

### 2.8 券商模拟盘只读同步（阶段 5 子项 4）

- 适配器 `src/ui/broker_sync.py`：默认未配置禁用；配置 `TB_BROKER_SYNC_URL`（可选 `TB_BROKER_SYNC_TOKEN` Bearer）后以 GET 拉取只读 JSON 端点并归一化持仓（契约见模块 docstring：`positions[].sym|symbol/qty|size/side|direction/entry|entry_px|avg_px/leverage/margin`，顶层可选 `account_value/cash/as_of`）。模块只发 GET，不含任何 POST/下单路径（测试静态断言）。
- 面板口径：`GET /api/risk` 的 `broker` 段与手动账户、策略模拟仓**分开标注**；60s 缓存，拉取失败回退上次成功快照并标 `stale=true`（无成功历史则 `ok=false`），未配置时 `configured=false`。看板风险卡在持仓页与告警页均有券商段落展示。
- 未指定具体券商与凭证前不臆测其私有接口：接入真实券商时只需实现其只读端点到上述契约的映射（或在本适配器加该券商的字段映射），凭证只放宿主环境文件。

### 2.9 链上推送门槛（阶段 5 排队项）

- 决策（julian 拍板）：标签含「噪音」的链上地址不再发邮件/电报、只落盘 `alert_events`（`suppressed:noise_label`）；所有链上事件低于金额门槛（`TB_CHAIN_PUSH_MIN_USD`，缺省 100,000 美元，按 `usd_at` 估值）不推送、只落盘（`suppressed:below_threshold`）；达门槛才推送并在文案标注美元估值，仍受告警中心 ack/snooze 门控（达门槛同时记为 critical 绕过静默）。
- 整点摘要：当日（本地零点后）达门槛的非噪音链上变动汇总为一行「链上大额变动今日 N 笔，合计 ≈$X」，无则不提；明细仍在看板链上监控与 `chain_txs` 落盘可查。

### 2.10 告警类型开关与降级口径（阶段 6 子项 1–2）

- 告警级反馈：`scripts/run_alert_level_report.py` 用 `alert_events` 全量事件按类型×15m/1h/4h/24h 统计命中率/平均方向收益/二项显著性（含 Bonferroni），产出 `experiments/*_stage6_alertlevel_<hash>.{json,md}`；首份报告（hash `6e9fdd79`）全部样本不足，无一类型证实优势。
- 决策见 `docs/decisions/2026-12-12_alert_downgrade.md`：六类统一纯播报口径（不宣称预测/命中率），类型级开关 `TB_ALERT_PUSH_<TYPE>=0`（FAST_MOVE/DIP/ROUND_LEVEL/NEWS/WHALE/CHAIN，缺省开）只落盘不推送；未来关停标准已预先登记（n≥100 且校正不显著/CI 上界<0.5）。

### 2.11 预测反馈自动化（阶段 6 子项 3）

- `scripts/run_feedback_cycle.py`：按阶段 3 口径重跑反馈报告（`experiments/*_stage3_feedback_*.{json,md}` 按日期归档）→ 与上期报告漂移对比（`src/research/feedback_drift.py`；命中率 |Δ|≥0.05、Brier |Δ|≥0.02、ECE |Δ|≥0.03，两侧 n≥100 才判定）→ 产出 `experiments/*_stage6_feedback_cycle_*.{json,md}`；超阈值经 Telegram（与看板同一凭据来源）告警，无凭据/失败在状态文件如实记录。
- 状态文件 `data/dashboard/feedback_cycle_state.json`（last_run_at/last_success_at/error/drift_alerts/delivery），供 `/api/health`（2.12）读取；循环失败也写状态并保留上次成功时刻。
- cron：`scripts/install_feedback_cron.sh`（幂等，每天 08:05，日志 `data/dashboard/feedback_cycle.log`）。

### 2.12 自身健康监控（阶段 6 子项 5）

- `Engine.own_health_snapshot()` 并入 `/api/health` 的 `own_health` 段：采集（预测周期 ok/err/连续失败轮次/成功率）、推送（attempted/suppressed 入队计数 + Notifier 电报实际投递 tg_ok/tg_fail/失败率/队列深度）、反馈循环（状态文件 last_success 年龄/error/漂移告警）。
- 降级条件（任一）：采集连续失败 ≥5 轮；电报投递 ≥10 条且失败率 >20%；反馈循环最近运行失败；反馈无成功 >26 小时（或服务运行 >26 小时仍从未成功）。
- 任一条件触发经 Telegram 告警 julian（同条件 24 小时去重，落 `alert_events` type=health）；整点摘要仅在异常时加一行「自身健康异常：…」，正常时不出现。

### 3. 备份与恢复说明

需要备份的数据分两部分：

**a) dashboard_server SQLite（`data/dashboard/*.db`：history.db / whale_watchlist.json / chain_txs.db 等）**

- SQLite 为 WAL 模式，备份必须用 `sqlite3 .backup` 或 Python `sqlite3.Connection.backup()`（直接 `cp` 可能拿到不一致快照）。
- 一键备份脚本（Python 标准库，见下）会做一致性快照 + 打包成带时间戳的 tar.gz。
- 恢复：停服务 → 解包覆盖 → 启动。`PRAGMA user_version` 版本检查会在启动时校验结构兼容性。

**b) 分层行情数据（`data/raw/`、`data/clean/`、`data/quarantine/` Parquet 分区）**

- 纯文件树，直接 `tar` 打包即可（原子写入已保证无半截文件）。
- 恢复：解包覆盖，无需迁移（无 schema 版本概念，Parquet 自描述）。

**备份命令示例（见 `scripts/backup.sh`）：**

```bash
# 备份 SQLite（一致性快照）+ 分层数据 + 状态文件，产出 data/backups/backup-<ts>.tar.gz
bash scripts/backup.sh

# 恢复（打回项 1 重写：先解包到临时 staging，校验 tar 完整性与 schema 版本通过后才做目录交换；
# 校验失败时原 data/ 原封不动。现有 data/ 改名 data.bak-<ts> 留底（不自动删除），
# data/backups/ 若在交换前存在会留在 data.bak-<ts>/backups/，恢复后新 data/backups/ 需重新备份生成。）
bash scripts/restore.sh data/backups/backup-<ts>.tar.gz
```

**备份内容清单：**

| 内容 | 路径 | 方式 |
|---|---|---|
| SQLite 库 | `data/dashboard/*.db` | `sqlite3 .backup`（一致性） |
| 分层行情 | `data/raw/`、`data/clean/`、`data/quarantine/` | 文件树 tar |
| 状态/配置 | `data/dashboard/*.json`、`data/*.txt` | 直接 tar |
| 日志 | `data/dashboard/dashboard.log*` | 可选排除 |

**恢复后自检：**

```bash
# 启动前先校验库结构版本（db.schema_version 应 == SCHEMA_VERSION）
PYTHONPATH=src .venv/bin/python -c "from ui.dashboard_server import DB, SCHEMA_VERSION; db = DB(__import__('pathlib').Path('data/dashboard/history.db')); print('schema_version =', db.schema_version, '(expected', SCHEMA_VERSION, ')')"

# 启动服务后访问 /api/health 与 /api/data_quality 确认恢复完整
curl -s http://127.0.0.1:8765/api/health | python3 -m json.tool
curl -s http://127.0.0.1:8765/api/data_quality | python3 -m json.tool
```

实演恢复（阶段 2 总验收前会再跑一次完整流程）：备份 → 删除/损坏库 → 恢复 → 启动 → 校验 `schema_version` 与 `/api/data_quality` 行数一致。

#### 多用户 / 换机注意事项（2026-12-14 块6 检查落地）

- **脚本本身无硬编码用户**：`backup.sh` / `restore.sh` 均以脚本位置推 `REPO_ROOT`，systemd 单元用 `%h`，任意 OS 用户在自己家目录 clone 后可直接跑；无 `/home/<user>` 写死路径。
- **一份 `data/` 只许一个用户跑**：两个 OS 用户共用同一仓库目录会互踩 SQLite/状态文件（同组用户可写）。多用户 = 每人独立 clone 与 `data/`，不要共享目录；备份 tar 含持仓与账户状态，脚本已 `chmod 600`，多用户机器上按用户私密文件保管。
- **凭据故意不在备份内**：`~/.forest-clock/telegram.json`、`resend.env`、`scan.env` 与 `~/.config/forest-clock/dashboard.env`（EnvironmentFile）均在仓库外（600），备份脚本不打包它们（防密钥随 tar 扩散）。换机恢复流程：restore 数据 → 单独把上述文件布回（600）→ 启动 → 看 `/api/health` 与一次整点推送确认通道恢复；缺凭据时服务能启动但电报/邮件哑火，先查这四个文件在不在、权限对不对。
- **restore 版本守卫**：读不到有效 `user_version`（空/非数字）直接拒绝恢复、原 `data/` 不动；`> SCHEMA_VERSION` 同样拒绝（旧代码不跑新结构）。
