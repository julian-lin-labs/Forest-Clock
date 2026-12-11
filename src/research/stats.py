"""
Phase 3 验证统计工具：二项检验、单样本 t 检验、子区间一致性指标。

全部用纯 Python math 模块实现，不引入 numpy/scipy——这是用户确认的范围
（严格 DSR/PBO 需要数值优化与正态分布数值积分，依赖 scipy，超出本阶段
"不引入新外部库"的约束；这里改用更朴素的二项/t 检验 + 子区间一致性占比）。

t 分布临界值采用硬编码的常用自由度查表（双侧检验，5%/1% 显著性水平），
不调用 scipy.stats.t.ppf。自由度超出表范围时，用正态分布临界值兜底
（自由度足够大时 t 分布收敛于正态分布，这是标准近似，不是偷懒）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# 双侧检验的正态分布临界值（自由度 -> 无穷大时的极限），用于自由度超出
# 查表范围时的兜底近似。
_Z_CRITICAL_05 = 1.96   # 5% 显著性水平（双侧）
_Z_CRITICAL_01 = 2.576  # 1% 显著性水平（双侧）

# 常用自由度的 t 分布双侧临界值查表（标准统计表，非计算得出）。
# key = 自由度 df，value = (5%临界值, 1%临界值)。
_T_CRITICAL_TABLE: dict[int, tuple[float, float]] = {
    1: (12.706, 63.657),
    2: (4.303, 9.925),
    3: (3.182, 5.841),
    4: (2.776, 4.604),
    5: (2.571, 4.032),
    6: (2.447, 3.707),
    7: (2.365, 3.499),
    8: (2.306, 3.355),
    9: (2.262, 3.250),
    10: (2.228, 3.169),
    15: (2.131, 2.947),
    20: (2.086, 2.845),
    25: (2.060, 2.787),
    30: (2.042, 2.750),
    40: (2.021, 2.704),
    60: (2.000, 2.660),
    120: (1.980, 2.617),
}


def _t_critical_values(df: int) -> tuple[float, float]:
    """查表获取给定自由度的 t 分布双侧临界值 (5%, 1%)。

    自由度不在表中时，取表中最接近且不超过 df 的键（更保守，临界值更大，
    不会把"不显著"误判为"显著"）；超出表的最大键（120）时，用正态分布
    临界值兜底（t 分布在自由度足够大时收敛于标准正态分布）。
    """
    if df < 1:
        raise ValueError(f"自由度必须 >= 1，收到：{df}")
    if df > 120:
        return (_Z_CRITICAL_05, _Z_CRITICAL_01)
    available_keys = sorted(k for k in _T_CRITICAL_TABLE if k <= df)
    key = available_keys[-1] if available_keys else 1
    return _T_CRITICAL_TABLE[key]


@dataclass(frozen=True)
class BinomialTestResult:
    """胜率二项检验结果（正态近似）。"""

    n_trades: int
    n_wins: int
    win_rate: float
    z_score: float | None  # N=0 或 N 太小导致标准误为 0 时为 None
    is_significant_05: bool  # 是否在 5% 水平下显著高于 50%
    note: str = ""


def binomial_win_rate_test(n_trades: int, n_wins: int) -> BinomialTestResult:
    """检验胜率是否显著高于 50%（二项分布的正态近似，双侧 z 检验思路简化为单侧判断）。

    Args:
        n_trades: 总交易次数，必须 >= 0。
        n_wins: 盈利交易次数，必须满足 0 <= n_wins <= n_trades。

    Returns:
        BinomialTestResult。n_trades == 0 时，z_score 为 None、
        is_significant_05 为 False，note 字段说明"无交易，无法检验"
        （边界处理要求 1：避免除零异常）。
    """
    if n_trades < 0:
        raise ValueError(f"n_trades 不能为负数：{n_trades}")
    if n_wins < 0 or n_wins > n_trades:
        raise ValueError(f"n_wins 必须在 [0, n_trades] 范围内：n_wins={n_wins}, n_trades={n_trades}")

    if n_trades == 0:
        return BinomialTestResult(
            n_trades=0, n_wins=0, win_rate=0.0, z_score=None,
            is_significant_05=False, note="无交易（N=0），无法进行胜率检验。",
        )

    win_rate = n_wins / n_trades
    standard_error = math.sqrt(0.25 / n_trades)
    z_score = (win_rate - 0.5) / standard_error
    is_significant = z_score > _Z_CRITICAL_05

    return BinomialTestResult(
        n_trades=n_trades, n_wins=n_wins, win_rate=win_rate, z_score=z_score,
        is_significant_05=is_significant,
        note=f"胜率 {win_rate:.2%}，z={z_score:.3f}（5%水平临界值 {_Z_CRITICAL_05}）。",
    )


@dataclass(frozen=True)
class TTestResult:
    """单样本 t 检验结果：收益率均值是否显著不为 0。"""

    n_observations: int
    mean: float
    std: float
    t_statistic: float | None  # std=0 或 n<2 时为 None
    is_significant_05: bool
    note: str = ""


def one_sample_t_test(returns: list[float]) -> TTestResult:
    """单样本 t 检验：给定一组收益率观测值，检验其均值是否显著不为 0。

    Args:
        returns: 收益率观测值列表（例如每个子区间的净收益率）。

    Returns:
        TTestResult。边界处理（要求 1）：
        - 空列表或只有 1 个观测值（自由度 df=n-1 < 1，样本标准差无定义）：
          t_statistic 为 None，note 说明样本量不足。
        - 标准差为 0（所有观测值完全相同，包括全部为 0 的退化情况）：
          t_statistic 为 None，note 说明方差为零无法计算 t 统计量，
          不会抛 ZeroDivisionError。
    """
    n = len(returns)
    if n < 2:
        return TTestResult(
            n_observations=n, mean=(returns[0] if n == 1 else 0.0), std=0.0,
            t_statistic=None, is_significant_05=False,
            note=f"观测值数量不足（n={n}，至少需要2个才能计算样本标准差），无法进行 t 检验。",
        )

    mean = sum(returns) / n
    variance = sum((r - mean) ** 2 for r in returns) / (n - 1)  # 样本方差（分母 n-1）
    std = math.sqrt(variance)

    if std == 0.0:
        return TTestResult(
            n_observations=n, mean=mean, std=0.0, t_statistic=None,
            is_significant_05=False,
            note=f"样本标准差为 0（全部 {n} 个观测值恒为 {mean}），无法计算 t 统计量。",
        )

    standard_error = std / math.sqrt(n)
    t_statistic = mean / standard_error
    df = n - 1
    t_crit_05, _t_crit_01 = _t_critical_values(df)
    is_significant = abs(t_statistic) > t_crit_05

    return TTestResult(
        n_observations=n, mean=mean, std=std, t_statistic=t_statistic,
        is_significant_05=is_significant,
        note=f"均值={mean:.6f}，t={t_statistic:.3f}（自由度{df}，5%水平双侧临界值{t_crit_05}）。",
    )


@dataclass(frozen=True)
class SubintervalConsistencyResult:
    """子区间一致性指标：滚动窗口中净收益为正的子区间占比。"""

    n_subintervals: int
    n_positive: int
    positive_ratio: float | None  # n_subintervals=0 时为 None
    is_consistent: bool  # 占比 >= 阈值（默认0.4）视为"基本一致"
    note: str = ""


def subinterval_consistency(
    net_pnls: list[float],
    *,
    consistency_threshold: float = 0.4,
) -> SubintervalConsistencyResult:
    """计算滚动窗口中净收益为正的子区间占比，作为过拟合/偶然性的简化提示指标。

    这不是严格的 Deflated Sharpe Ratio 或 CSCV 式 PBO（那些需要多组候选参数
    的试验集合才有意义，而本阶段的基线是零参数网格搜索）。这里只是一个朴素的
    "结果是否对子区间划分敏感"的提示：占比过低说明全区间汇总的正收益可能
    只是少数子区间贡献的，不建议直接采信全区间数字。

    Args:
        net_pnls: 每个子区间的净收益列表（正数视为该子区间盈利）。
        consistency_threshold: 判定"一致"的占比阈值，默认 0.4（即至少 40%
            的子区间为正才算基本一致；这是一个保守阈值，不是严格统计检验）。

    Returns:
        SubintervalConsistencyResult。空列表（n_subintervals=0）时
        positive_ratio 为 None，is_consistent 为 False，note 说明无子区间
        可供统计（边界处理要求 1：避免除零异常）。
    """
    n = len(net_pnls)
    if n == 0:
        return SubintervalConsistencyResult(
            n_subintervals=0, n_positive=0, positive_ratio=None,
            is_consistent=False, note="无子区间数据，无法计算一致性占比。",
        )

    n_positive = sum(1 for pnl in net_pnls if pnl > 0)
    ratio = n_positive / n
    is_consistent = ratio >= consistency_threshold

    return SubintervalConsistencyResult(
        n_subintervals=n, n_positive=n_positive, positive_ratio=ratio,
        is_consistent=is_consistent,
        note=(
            f"{n_positive}/{n} ({ratio:.1%}) 个子区间净收益为正"
            f"（阈值{consistency_threshold:.0%}）。"
            + ("" if is_consistent else " 占比偏低，结果可能对子区间划分敏感，不建议直接采信全区间汇总数字。")
        ),
    )
