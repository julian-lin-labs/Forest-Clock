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
