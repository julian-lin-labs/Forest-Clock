# 阶段 7 子项 1–2：品牌与设计规范

## Logo 定版

- 文件：`assets/logo.png`（512×512 PNG，由 julian 2026-12-12 转交的定版 JPG 年轮截面手绘稿转换入仓；原始稿为年轮 + 时钟指针 + 深绿粗描边手绘风）。
- 用途：页眉品牌图（34px）、favicon（`/logo.png`，`/favicon.ico` 与 `/apple-touch-icon.png` 同源出图，见 `dashboard_server` 路由）、PWA touch icon。
- 品牌色采样（对原图做 10 色中位切分的主色调）：深绿 `#195432`、浅绿 `#d1e4d4`、中绿 `#67957a`、纸面白灰 `#f1f1ef`。

## 设计 tokens（单一真身）

全部定义在 `src/ui/page_html.py` 的 `DESIGN_TOKENS`，构建 `PAGE` 时生成
`:root` CSS 变量并替换 JS 图表色；页面其余部分只引用 `var(--token)`，
回归测试守护「:root 之外不出现非 tokens 注入的十六进制色值」。

| 类别 | tokens | 说明 |
|---|---|---|
| 品牌/表面（浅） | `--brand #195432`、`--brand-mid #67957a`、`--brand-soft #d1e4d4`、`--brand-paper #f1f1ef`、`--bg #f1f1ef`、`--card #fcfdfc`、`--fg #1d2b24`、`--mu #4d5a52`、`--bd #d9ded9`、`--tag #e3efe5` | 白灰底 + 深绿品牌；深色方案同名变量在 `@media(prefers-color-scheme:dark)` 覆盖 |
| 语义色 | `--up #0e7a3d`、`--dn #c2253d`、`--ac #195432`、`--warn-bg/fg/bd` | 涨绿跌红之外必须同时有文字/符号（▲▼/多空文案），禁止仅靠颜色传达方向 |
| 间距 | `--sp1 4 / --sp2 8 / --sp3 12 / --sp4 14 / --sp5 20px` | 卡片 padding、网格 gap、页眉间距取自此表 |
| 圆角 | `--r-xs 4 / --r-sm 8 / --r-md 12 / --r-lg 14 / --r-pill 999px` | 卡片 --r-lg、控件 --r-sm、chip/seg --r-pill |
| 字体 | `--font-ui` 系统字体栈、`--fs-xs 12 / --fs-sm 12.5 / --fs-base 14 / --fs-lg 16 / --fs-xl 26 / --fs-price 40px` | 数字区（价格/统计/表格/kv）加 `tabular-nums` 防跳动 |

JS 图表色（canvas 无法读 CSS 变量）同样由 tokens 注入：`KCOL` 与
`KCOLP` 调色板、校准图折线色都在 `DESIGN_TOKENS["js"]`。

## 金融类反模式清单（已逐项落实，参考 ui-ux-pro-max 的金融类清单口径）

- 禁止仅用红/绿传达涨跌：所有方向同时给出文字（多/空/看涨概率）与符号。
- 禁止无样本量的预测数字裸奔：概率旁必须带样本量与历史命中/未证实标注（阶段 6 子项 4，随重做保留）。
- 禁止低对比度灰字：正文/次要文字对底色对比度 ≥4.5:1（回归测试以 WCAG 相对亮度计算校验 fg/mu/up/dn/brand）。
- 禁止小触控目标：移动端按钮/分段控件/底栏 min-height 44px；`:focus-visible` 焦点环保留。
- 禁止数字抖动：价格与统计数字 `tabular-nums`。
- 禁止动效不可关：`prefers-reduced-motion` 全局关闭过渡/动画（既有，保留）。
- 禁止假实时：数据时间戳（as_of/更新时间/到期核对）必须可见（既有，保留）。

## 四页重做范围（子项 2）

看板（行情）、仓位（含巨鲸双标签页）、告警、新闻四视图统一引用 tokens 与
组件样式（card/btn/seg/chip），移动端优先（≤820px 单列 + 底部导航）。
全部既有功能与诚实标注保留；前端回归冒烟扩展为真实执行
`renderWhaleList`（普通/编辑态）、`renderTop`、`renderCards`、
`renderAlerts`、`renderRisk`（`tests/test_frontend_regression.py`）。

### 产品规划第三版落地（design/product-spec-v3.md + prototype-v3.html）

- 三页（行情/仓位/消息）+ 双菜单：左上 ☰ 总菜单（通知设置/巨鲸管理/链上地址/模拟账户/运行状态 + 调试与反馈：测试通知/日志/反馈/关于），右上 ··· 页内菜单随页变化（行情：图表样式/预测线/历史判断/标的管理；仓位：下单/账户切换/重置本金；消息：全部已读/静默设置/新闻来源）。底部胶囊三页常显。
- 下拉刷新改第三版横向进度条（细条展开、成功变绿失败变红、1 秒消失），仍是唯一刷新入口。
- 行情页：分段中文（比特币/以太坊/股票），选股票隐藏巨鲸板块；仓位页资产一句话盈亏 + 持仓卡片（方向/类型徽标、数量/买入/现价、平仓）+ 风险一句话，下单收进折叠；消息页提醒/新闻分段，健康只留一句话，链上追踪入口接真实地址面板，新闻标题英文标注 + 影响人话。
- 巨鲸第一页只留两行汇总（加入后总盈亏/其中浮盈浮亏，数据来自 whale_history 台账）+「查看历史 ›」展开详情（已落袋/胜率/最赚最亏/擅长/最近动作/月度/收益曲线/事件时间线）。

## 第一验收补（2026-12-12）：手机/Tailscale 慢、真移动适配、刷新按钮

### 原型第二版 + iOS 交互规范落地（design/prototype-v2.html、design/ios-interaction-spec.md）

- 下拉刷新为唯一刷新入口（跟手阻尼+菊花，FCUI pullToRefresh 按修订版原型实现）；菜单与页面均无刷新按钮；次要功能全收 ··· 底部面板（通知设置/巨鲸管理/链上地址/模拟账户/运行状态）。
- 通知设置按规范分组：行情提醒 6 项开关 + 每只巨鲸单独设置（点进二级面板设电报/邮件/整点汇报），整行可点切换；开关接真实后端（见 /api/settings）。
- 巨鲸一级菜单横排胶囊 + 持仓卡片（账户价值/加入后盈亏/方向与杠杆徽标/展开全部）；管理（关注/门槛/移除）收进巨鲸管理面板。
- 预测只留人话（大字结论+把握句+区间+琥珀提示徽标），技术数据折叠在「查看详情」；涨跌幅全中文网格；正文 15px；危险操作底部确认面板红色按钮（禁 alert/confirm/prompt）；数字输入 inputmode=decimal；预测卡骨架屏防白屏；页面只上下滑。

- 传输：`_send` 对文本/JSON 响应自动 gzip（客户端接受时）；`/api/state` 带 ETag，
  前端 `api()` 缓存并条件请求（304 零正文）；轮询 2s→5s、图表 tail 仅页面可见时拉、
  健康面板关闭时不拉 `/api/health`；Logo 出 192px Web 版（39KB，512 母版留仓）。
- 移动端走**响应式真适配**而非分路由：同一 URL/同一 PWA 入口下，≤820px 单列、
  底栏导航、控件 ≥44px、正文 15px、表格横滑、页眉 chips 整行防截断；
  分路由会破坏已保存到桌面的入口并复制维护面，故不采。
- 刷新按钮改图标组件 `.iconbtn`（内联描边 SVG + 按压旋转加载态 + aria-busy），
  页眉与告警页两处同形。

## 第一验收修复（2026-12-12，julian 实机打回四条）

技能状态：**ui-ux-pro-max 已安装**（`~/.hermes/skills/ui-ux-pro-max`，源
nextlevelbuilder/ui-ux-pro-max-skill v2.15.0 的预置技能包）并实际用于本轮。
采用其优先级规则：P1 无障碍（对比度/aria/focus）、P2 触控 44px、
P3 性能（缓存降请求成本、轮询防重入）、P4 SVG 图标禁 emoji、
P6 语义 tokens 禁散落 hex、P9 底部导航 ≤5、P10 图表不只靠颜色。
如实说明两点回退：`--design-system` 搜索返回的通用深色 palette 与
定版 Logo 品牌（浅色纸面+深绿，julian 定版）冲突，未采纳，保留品牌 tokens；
icons 域两次搜索（"bottom navigation icons"/"navigation bar"）均 0 命中，
按 P4 通用规范手绘统一描边集（24 网格、1.8 stroke、currentColor）。

逐条修复：

1. **巨鲸 1-5 不显示**：数据层无误（`/api/state` 五只齐全、快照 ok），
   根因是 `/api/state` 冷组装 4.3s 拖住首屏渲染。修：`_px` 改走内存行情、
   快照 5s 缓存 + stale-while-revalidate、启动预热、进仓位页走
   `/api/whale` 快接口先行渲染、poll 防重入。另把「巨鲸5」更名为「巨鲸5号」统一编号。
2. **加载慢**：同根。修复后 `/api/state` 冷 1.96s（重启后首击，后台预热后
   常态 <5ms）、`/api/risk` 冷 1.39s → 热 <1ms（10s 缓存）。
3. **UI 没变绿**：品牌色此前只落在选中 pill。现页眉整条深绿渐变
   （`--hdr-bg→--hdr-grad`、文字 `--hdr-fg`、底边框 `--brand-soft`）、
   页面顶部 brand-soft 渐变、卡片标题 brand 色、移动底栏选中态与顶边品牌色。
4. **小图标**：底部导航改统一描边 SVG（行情折线/仓位钱包/告警铃铛/新闻文档，
   `svgIcon()` + `NAVICONS`），去掉导航、卡片标题、账户分段里的装饰 emoji。
