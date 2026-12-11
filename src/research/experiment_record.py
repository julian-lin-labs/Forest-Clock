"""
实验记录生成（对应 docs/experiment_spec.md 的模板与存放规范）。

每次跑一个基线回测，都应该调用 write_experiment_record() 在 experiments/
目录下生成一份按 experiment_spec.md 模板填写的记录，确保"结果对了但不知道
为什么/用的什么数据"这种情况不会发生。

Phase 3 新增 write_validation_experiment_record()，用于滚动验证结果的记录
（独立于下面 Phase 2 的单次回测记录函数，不修改既有函数签名，避免破坏
Phase 2 已有调用方）。
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone

from research.backtest import BacktestResult
from research.validation import RollingValidationResult

DEFAULT_EXPERIMENTS_DIR = "experiments"


@dataclass(frozen=True)
class ExperimentContext:
    """一次实验运行的上下文信息（对应 experiment_spec.md 模板的"输入与配置"部分）。"""

    experiment_id: str
    executed_by: str
    experiment_type: str
    phase: str
    data_symbol: str
    data_time_range: str
    config_path: str
    git_commit: str | None = None


def get_current_git_commit(repo_root: str | None = None) -> str | None:
    """尽力获取当前 git commit hash，失败时返回 None（不阻塞实验记录生成）。"""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _format_result_summary(result: BacktestResult) -> str:
    lines = [
        f"- **symbol：** {result.symbol}",
        f"- **基线名称：** {result.baseline_name}",
        f"- **成交次数：** {result.trade_count}",
        f"- **毛收益（未扣成本）：** {result.total_gross_pnl:.6f}",
        f"- **总摩擦成本（手续费+点差+滑点+资金费率）：** {result.total_cost:.6f}",
        f"- **净收益（扣除全部成本后）：** {result.total_net_pnl:.6f}",
    ]
    return "\n".join(lines)


def build_experiment_record(
    context: ExperimentContext,
    result: BacktestResult,
    *,
    goal: str,
    execution_notes: str = "",
    issues: str = "无",
    conclusion: str = "",
) -> str:
    """按 experiment_spec.md §2 的模板拼出一份完整的实验记录 markdown 文本。"""
    git_commit_display = context.git_commit or "<未能自动获取，需手动补充>"
    return f"""# 实验记录

- **实验编号：** {context.experiment_id}
- **日期：** {datetime.now(timezone.utc).date().isoformat()}
- **执行人：** {context.executed_by}
- **实验类型：** {context.experiment_type}
- **关联 Phase：** {context.phase}

## 目标

{goal}

## 输入与配置

- **数据范围：** {context.data_symbol}, {context.data_time_range}
- **代码版本：** {git_commit_display}
- **配置文件：** {context.config_path}
- **随机种子（如适用）：** 不适用（三个基线均为确定性规则，无随机性）

## 执行过程

{execution_notes or "按 research.backtest.run_signal_backtest 跑一次完整回测，信号函数见 research.baselines。"}

## 结果

{_format_result_summary(result)}

## 校准与对账（如适用）

不适用（本实验非"预测类"实验，不涉及 experiment_spec.md §3 的预测追踪字段）。

## 问题与异常

{issues}

## 结论与后续

{conclusion or "基线结果已记录，供后续阶段的策略方法与此对照。"}
"""


def write_experiment_record(
    context: ExperimentContext,
    result: BacktestResult,
    *,
    goal: str,
    short_topic: str,
    execution_notes: str = "",
    issues: str = "无",
    conclusion: str = "",
    experiments_dir: str = DEFAULT_EXPERIMENTS_DIR,
) -> str:
    """生成并写入一份实验记录文件，文件名遵循 experiments/<YYYYMMDD>_<主题>.md 规范。

    Returns:
        写入的文件路径。
    """
    os.makedirs(experiments_dir, exist_ok=True)
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    filename = f"{date_str}_{short_topic}.md"
    file_path = os.path.join(experiments_dir, filename)

    content = build_experiment_record(
        context,
        result,
        goal=goal,
        execution_notes=execution_notes,
        issues=issues,
        conclusion=conclusion,
    )
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(content)
    return file_path


# ---------------------------------------------------------------------------
# Phase 3：滚动验证结果的实验记录（独立于上面 Phase 2 的单次回测记录，
# 不修改既有函数签名，避免破坏 Phase 2 已有调用方）。
# ---------------------------------------------------------------------------


def _format_validation_summary(result: RollingValidationResult) -> str:
    lines = [
        f"- **symbol：** {result.symbol}",
        f"- **基线名称：** {result.baseline_name}",
        f"- **子区间数量：** {len(result.subinterval_results)}",
        f"- **全部子区间合计成交次数：** {result.total_trades}",
        f"- **全部子区间合计净收益：** {result.total_net_pnl:.6f}",
    ]
    return "\n".join(lines)


def _format_subinterval_table(result: RollingValidationResult) -> str:
    """子区间边界时间点 + 结果的明细表格（可复现性要求：必须能还原切分方式）。"""
    header = "| 子区间 | start | end (as_of_end) | 成交次数 | 净收益 | 净收益率 |"
    separator = "|---|---|---|---|---|---|"
    rows = [header, separator]
    for i, sub in enumerate(result.subinterval_results):
        rows.append(
            f"| {i + 1} | {sub.window.start.isoformat()} | {sub.window.end.isoformat()} | "
            f"{sub.backtest_result.trade_count} | {sub.backtest_result.total_net_pnl:.6f} | "
            f"{sub.net_return_rate:.6f} |"
        )
    return "\n".join(rows)


def _format_significance_section(result: RollingValidationResult) -> str:
    """显著性检验与子区间一致性结果（experiment_spec.md"校验与对账"字段首次真正用上）。"""
    return "\n".join([
        f"- **胜率二项检验：** {result.win_rate_test.note}",
        f"- **收益率单样本t检验：** {result.return_t_test.note}",
        f"- **子区间一致性：** {result.consistency.note}",
    ])


def build_validation_experiment_record(
    context: ExperimentContext,
    result: RollingValidationResult,
    *,
    goal: str,
    window_description: str,
    execution_notes: str = "",
    issues: str = "无",
    conclusion: str = "",
) -> str:
    """按 experiment_spec.md §2 的模板拼出一份滚动验证实验记录。

    与 build_experiment_record 的区别：这里把"校验与对账"字段真正用来填写
    显著性检验结果（Phase 2 的单次基线实验因为不是预测类实验，该字段一直
    标注"不适用"；滚动验证的统计检验正是这个字段的用途）。
    """
    git_commit_display = context.git_commit or "<未能自动获取，需手动补充>"
    return f"""# 实验记录

- **实验编号：** {context.experiment_id}
- **日期：** {datetime.now(timezone.utc).date().isoformat()}
- **执行人：** {context.executed_by}
- **实验类型：** {context.experiment_type}
- **关联 Phase：** {context.phase}

## 目标

{goal}

## 输入与配置

- **数据范围：** {context.data_symbol}, {context.data_time_range}
- **代码版本：** {git_commit_display}
- **配置文件：** {context.config_path}
- **滚动窗口切分方式：** {window_description}
- **随机种子（如适用）：** 不适用（确定性规则 + 固定窗口切分，无随机性）

## 执行过程

{execution_notes or "按 research.validation.run_rolling_validation 对全区间数据做固定窗口滚动切分，每个子区间独立调用 research.backtest.run_signal_backtest。"}

## 结果

{_format_validation_summary(result)}

### 子区间明细（切分边界可复现）

{_format_subinterval_table(result)}

## 校验与对账

{_format_significance_section(result)}

## 问题与异常

{issues}

## 结论与后续

{conclusion or "滚动验证结果已记录，供后续阶段判断该基线是否值得作为更复杂方法的参照基准。"}
"""


def write_validation_experiment_record(
    context: ExperimentContext,
    result: RollingValidationResult,
    *,
    goal: str,
    window_description: str,
    short_topic: str,
    execution_notes: str = "",
    issues: str = "无",
    conclusion: str = "",
    experiments_dir: str = DEFAULT_EXPERIMENTS_DIR,
) -> str:
    """生成并写入一份滚动验证实验记录文件，文件名规则同 write_experiment_record。"""
    os.makedirs(experiments_dir, exist_ok=True)
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    filename = f"{date_str}_{short_topic}.md"
    file_path = os.path.join(experiments_dir, filename)

    content = build_validation_experiment_record(
        context,
        result,
        goal=goal,
        window_description=window_description,
        execution_notes=execution_notes,
        issues=issues,
        conclusion=conclusion,
    )
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(content)
    return file_path
