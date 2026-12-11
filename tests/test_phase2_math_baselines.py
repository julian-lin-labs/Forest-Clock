"""
Phase 2 数学基线测试：PIT 读取、撮合规则、成本扣减、三个基线信号与实验记录生成。

对应用户批准的验收标准（6 项既定测试 + 动量/反转基线专项测试 + 资金费率
正负方向覆盖）。
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pytest

from common.time_utils import assert_no_lookahead
from research.backtest import BacktestResult, Signal, Trade, run_signal_backtest
from research.baselines import (
    buy_and_hold_signal,
    make_momentum_signal,
    make_sma_crossover_signal,
    momentum_signal,
    sma_crossover_signal,
)
from research.costs import (
    CostAssumptions,
    funding_cost,
    load_cost_assumptions,
    total_round_trip_cost,
    trade_cost,
)
from research.data_access import FundingPayment, OhlcvBar, bars_as_of, funding_payments_as_of
from research.experiment_record import ExperimentContext, write_experiment_record


def _utc(*args, **kwargs) -> datetime:
    return datetime(*args, tzinfo=timezone.utc, **kwargs)


def _make_bar(minute_offset: int, close: float, *, open_: float | None = None) -> OhlcvBar:
    """构造一根测试用 K 线：event_time 从基准时刻起每分钟递增一根。"""
    et = _utc(2026, 12, 6, 0, 0, 0) + timedelta(minutes=minute_offset)
    return OhlcvBar(
        event_time=et,
        available_at=et,
        open=open_ if open_ is not None else close,
        high=close,
        low=close,
        close=close,
        volume=1.0,
    )


# ---------------------------------------------------------------------------
# 1. test_pit_read_no_lookahead
# ---------------------------------------------------------------------------


class TestPitReadNoLookahead:
    """验证按 PIT 规则读取的数据集中不存在 available_at > t 的行。"""

    def test_bars_as_of_excludes_future_rows(self):
        cutoff = _utc(2026, 12, 6, 0, 2, 0)
        bars = [_make_bar(0, 100.0), _make_bar(1, 101.0), _make_bar(5, 999.0)]

        visible = bars_as_of(bars, cutoff)

        assert all(b.available_at <= cutoff for b in visible)
        assert len(visible) == 2

    def test_bars_as_of_raises_if_lookahead_sneaks_in(self):
        """assert_no_lookahead 应独立捕获违规，不依赖上游过滤是否正确执行。"""
        cutoff = _utc(2026, 12, 6, 0, 0, 0)
        leaked = [_make_bar(1, 100.0)]  # available_at 晚于 cutoff，故意不过滤直接断言

        with pytest.raises(AssertionError):
            assert_no_lookahead(leaked, cutoff, available_at_getter=lambda b: b.available_at)

    def test_funding_payments_as_of_excludes_future_rows(self):
        cutoff = _utc(2026, 12, 6, 0, 1, 0)
        payments = [
            FundingPayment(_utc(2026, 12, 6, 0, 0, 0), _utc(2026, 12, 6, 0, 0, 0), 0.0001),
            FundingPayment(_utc(2026, 12, 6, 0, 5, 0), _utc(2026, 12, 6, 0, 5, 0), 0.0002),
        ]

        visible = funding_payments_as_of(payments, cutoff)

        assert len(visible) == 1
        assert visible[0].funding_rate == 0.0001


# ---------------------------------------------------------------------------
# 2. test_signal_uses_next_bar_open
# ---------------------------------------------------------------------------


class TestSignalUsesNextBarOpen:
    """验证信号在 K 线 i 产生后，成交价取的是 K 线 i+1 的开盘价，不是收盘价。"""

    def test_entry_price_is_next_bar_open_not_signal_bar_close(self):
        bars = [
            _make_bar(0, close=100.0, open_=100.0),
            _make_bar(1, close=105.0, open_=102.0),  # 信号产生的下一根：open=102, close=105
            _make_bar(2, close=103.0, open_=104.0),
        ]

        def always_long(bars_so_far: list[OhlcvBar]) -> Signal:
            if len(bars_so_far) == 1:
                return Signal.GO_LONG
            return Signal.HOLD

        result = run_signal_backtest(
            symbol="BTCUSDT",
            baseline_name="test",
            bars=bars,
            funding_payments=[],
            signal_fn=always_long,
            assumptions=CostAssumptions(),
        )

        # 信号在 bars[0]（i=0）产生，成交价必须是 bars[1].open=102.0，不是 bars[0].close=100.0。
        assert result.trades[0].entry_price == 102.0
        assert result.trades[0].entry_price != bars[0].close

    def test_exit_price_is_next_bar_open(self):
        bars = [
            _make_bar(0, close=100.0, open_=100.0),
            _make_bar(1, close=105.0, open_=102.0),
            _make_bar(2, close=110.0, open_=108.0),
        ]

        def long_then_flat(bars_so_far: list[OhlcvBar]) -> Signal:
            if len(bars_so_far) == 1:
                return Signal.GO_LONG
            if len(bars_so_far) == 2:
                return Signal.GO_FLAT
            return Signal.HOLD

        result = run_signal_backtest(
            symbol="BTCUSDT",
            baseline_name="test",
            bars=bars,
            funding_payments=[],
            signal_fn=long_then_flat,
            assumptions=CostAssumptions(),
        )

        assert result.trades[0].exit_price == 108.0  # bars[2].open，不是 bars[1].close=105.0


# ---------------------------------------------------------------------------
# 3. test_cost_deduction_all_four_items
# ---------------------------------------------------------------------------


class TestCostDeductionAllFourItems:
    """验证净收益计算中，手续费/点差/滑点/资金费率四项都被扣减，缺一项测试失败。"""

    def test_trade_cost_includes_fee_spread_slippage(self):
        assumptions = CostAssumptions(
            maker_fee_rate=0.0002, taker_fee_rate=0.0004, spread_bps=1.0, slippage_bps=2.0
        )
        cost = trade_cost(10_000.0, assumptions, is_taker=True)

        expected_fee = 10_000.0 * 0.0004
        expected_spread = 10_000.0 * (1.0 / 10_000.0)
        expected_slippage = 10_000.0 * (2.0 / 10_000.0)
        assert cost == pytest.approx(expected_fee + expected_spread + expected_slippage)

    def test_net_pnl_deducts_funding_rate_too(self):
        trade = Trade(
            entry_time=_utc(2026, 12, 6, 0, 0, 0),
            entry_price=100.0,
            exit_time=_utc(2026, 12, 6, 1, 0, 0),
            exit_price=110.0,
            funding_payments=[0.5, -0.1],  # 一次支出、一次收入
        )
        assumptions = CostAssumptions()

        net = trade.net_pnl(assumptions)
        gross = trade.gross_pnl
        entry_cost = trade_cost(100.0, assumptions)
        exit_cost = trade_cost(110.0, assumptions)
        funding_total = 0.5 + (-0.1)

        assert net == pytest.approx(gross - entry_cost - exit_cost - funding_total)

    def test_total_round_trip_cost_sums_all_four_items(self):
        assumptions = CostAssumptions()
        cost = total_round_trip_cost(
            entry_notional=100.0,
            exit_notional=110.0,
            assumptions=assumptions,
            funding_payments=[0.2, 0.3],
        )
        expected = trade_cost(100.0, assumptions) + trade_cost(110.0, assumptions) + 0.5
        assert cost == pytest.approx(expected)

    def test_missing_any_one_cost_item_changes_result(self):
        """若只算手续费、漏掉点差/滑点/资金费率，结果应与完整四项计算不同（反证缺一不可）。"""
        assumptions = CostAssumptions()
        full_cost = total_round_trip_cost(100.0, 110.0, assumptions, funding_payments=[1.0])
        fee_only = 100.0 * assumptions.taker_fee_rate + 110.0 * assumptions.taker_fee_rate

        assert full_cost != pytest.approx(fee_only)


class TestFundingCostDirection:
    """资金费率方向测试：多头/空头在正负费率下的现金流方向必须符合约定。"""

    def test_positive_funding_rate_long_pays(self):
        cost = funding_cost(1000.0, funding_rate=0.001, is_long=True)
        assert cost > 0  # 多头支出

    def test_positive_funding_rate_short_receives(self):
        cost = funding_cost(1000.0, funding_rate=0.001, is_long=False)
        assert cost < 0  # 空头收入

    def test_negative_funding_rate_long_receives(self):
        cost = funding_cost(1000.0, funding_rate=-0.001, is_long=True)
        assert cost < 0  # 多头收入

    def test_negative_funding_rate_short_pays(self):
        cost = funding_cost(1000.0, funding_rate=-0.001, is_long=False)
        assert cost > 0  # 空头支出

    def test_negative_position_notional_raises(self):
        with pytest.raises(ValueError):
            funding_cost(-1.0, funding_rate=0.001, is_long=True)


class TestLoadCostAssumptions:
    """配置加载：缺失文件回退默认值，存在文件则按内容覆盖。"""

    def test_missing_config_falls_back_to_defaults(self):
        result = load_cost_assumptions(config_path="/nonexistent/path/cost.yaml")
        assert result == CostAssumptions()

    def test_existing_config_overrides_defaults(self, tmp_path):
        config_file = tmp_path / "cost.yaml"
        config_file.write_text(
            "maker_fee_rate: 0.0001\ntaker_fee_rate: 0.0003\nspread_bps: 0.5\nslippage_bps: 1.5\n",
            encoding="utf-8",
        )
        result = load_cost_assumptions(config_path=str(config_file))
        assert result.maker_fee_rate == 0.0001
        assert result.taker_fee_rate == 0.0003
        assert result.spread_bps == 0.5
        assert result.slippage_bps == 1.5


# ---------------------------------------------------------------------------
# 4. test_buy_and_hold_baseline
# ---------------------------------------------------------------------------


class TestBuyAndHoldBaseline:
    """验证买入持有基线的收益计算结果和手算值一致。"""

    def test_known_price_series_matches_hand_calculation(self):
        bars = [
            _make_bar(0, close=100.0, open_=100.0),
            _make_bar(1, close=105.0, open_=102.0),
            _make_bar(2, close=110.0, open_=108.0),
        ]

        result = run_signal_backtest(
            symbol="BTCUSDT",
            baseline_name="buy_and_hold",
            bars=bars,
            funding_payments=[],
            signal_fn=buy_and_hold_signal,
            assumptions=CostAssumptions(),
        )

        # 第一根K线建仓（成交价=bars[1].open=102.0），一路持有到最后一根强制平仓
        # （成交价=bars[-1].close=110.0）。
        assert result.trade_count == 1
        trade = result.trades[0]
        assert trade.entry_price == 102.0
        assert trade.exit_price == 110.0
        assert trade.gross_pnl == pytest.approx(110.0 - 102.0)

    def test_buy_and_hold_signal_function_directly(self):
        assert buy_and_hold_signal([_make_bar(0, 100.0)]) == Signal.GO_LONG
        assert buy_and_hold_signal([_make_bar(0, 100.0), _make_bar(1, 101.0)]) == Signal.HOLD


# ---------------------------------------------------------------------------
# 5. test_sma_crossover_signal_generation
# ---------------------------------------------------------------------------


class TestSmaCrossoverSignalGeneration:
    """验证均线交叉场景下金叉/死叉信号生成时点正确。"""

    def test_invalid_window_raises(self):
        with pytest.raises(ValueError):
            make_sma_crossover_signal(fast_window=60, slow_window=20)

    def test_golden_cross_triggers_go_long(self):
        signal_fn = make_sma_crossover_signal(fast_window=2, slow_window=3)
        # 构造一个持续下跌后在最后一步急剧反转向上的序列：下跌阶段快线跟跌更紧贴
        # （fast <= slow），反转后快线迅速冲高越过慢线（fast > slow），形成金叉。
        closes = [20.0, 19.0, 18.0, 17.0, 16.0, 15.0, 30.0]
        bars = [_make_bar(i, c) for i, c in enumerate(closes)]

        signal = signal_fn(bars)

        assert signal == Signal.GO_LONG

    def test_death_cross_triggers_go_flat(self):
        signal_fn = make_sma_crossover_signal(fast_window=2, slow_window=3)
        # 金叉场景的镜像：持续上涨后在最后一步急剧反转向下，形成死叉。
        closes = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 1.0]
        bars = [_make_bar(i, c) for i, c in enumerate(closes)]

        signal = signal_fn(bars)

        assert signal == Signal.GO_FLAT

    def test_insufficient_bars_holds(self):
        signal_fn = make_sma_crossover_signal(fast_window=20, slow_window=60)
        bars = [_make_bar(0, 100.0), _make_bar(1, 101.0)]

        assert signal_fn(bars) == Signal.HOLD

    def test_default_signal_uses_default_windows(self):
        # 默认导出的 sma_crossover_signal 应能直接调用而不报错。
        bars = [_make_bar(i, 100.0 + i) for i in range(70)]
        result = sma_crossover_signal(bars)
        assert result in (Signal.HOLD, Signal.GO_LONG, Signal.GO_FLAT)


# ---------------------------------------------------------------------------
# 6. test_experiment_record_written
# ---------------------------------------------------------------------------


class TestExperimentRecordWritten:
    """验证跑完一次基线后，experiments/ 下确实生成了符合模板字段的记录文件。"""

    def test_write_experiment_record_creates_file_with_expected_fields(self, tmp_path):
        experiments_dir = str(tmp_path / "experiments")
        context = ExperimentContext(
            experiment_id="EXP-TEST-01",
            executed_by="pytest",
            experiment_type="回测",
            phase="Phase 2",
            data_symbol="BTCUSDT",
            data_time_range="2026-12-01 ~ 2026-12-02",
            config_path="configs/cost_defaults.yaml",
        )
        result = BacktestResult(
            symbol="BTCUSDT", baseline_name="buy_and_hold", trades=[], assumptions=CostAssumptions()
        )

        file_path = write_experiment_record(
            context, result, goal="测试实验记录生成", short_topic="unit_test_baseline",
            experiments_dir=experiments_dir,
        )

        assert os.path.exists(file_path)
        content = open(file_path, encoding="utf-8").read()
        assert "EXP-TEST-01" in content
        assert "BTCUSDT" in content
        assert "buy_and_hold" in content
        assert "Phase 2" in content

    def test_filename_follows_yyyymmdd_topic_convention(self, tmp_path):
        experiments_dir = str(tmp_path / "experiments")
        context = ExperimentContext(
            experiment_id="EXP-TEST-02", executed_by="pytest", experiment_type="回测",
            phase="Phase 2", data_symbol="ETHUSDT", data_time_range="n/a",
            config_path="configs/cost_defaults.yaml",
        )
        result = BacktestResult(
            symbol="ETHUSDT", baseline_name="sma_crossover", trades=[], assumptions=CostAssumptions()
        )

        file_path = write_experiment_record(
            context, result, goal="test", short_topic="my_topic", experiments_dir=experiments_dir,
        )

        basename = os.path.basename(file_path)
        date_part, rest = basename.split("_", 1)
        assert len(date_part) == 8 and date_part.isdigit()
        assert rest == "my_topic.md"


# ---------------------------------------------------------------------------
# 补充：动量/反转基线专项测试
# ---------------------------------------------------------------------------


class TestMomentumReversalBaseline:
    """动量/反转基线：过去 N 分钟收益率符号驱动的信号正确性。"""

    def test_invalid_window_raises(self):
        with pytest.raises(ValueError):
            make_momentum_signal(window_minutes=0)

    def test_positive_past_return_triggers_go_long(self):
        signal_fn = make_momentum_signal(window_minutes=3)
        closes = [100.0, 100.0, 100.0, 110.0]  # 过去3分钟收益率为正
        bars = [_make_bar(i, c) for i, c in enumerate(closes)]

        assert signal_fn(bars) == Signal.GO_LONG

    def test_negative_past_return_triggers_go_flat(self):
        signal_fn = make_momentum_signal(window_minutes=3)
        closes = [100.0, 100.0, 100.0, 90.0]  # 过去3分钟收益率为负
        bars = [_make_bar(i, c) for i, c in enumerate(closes)]

        assert signal_fn(bars) == Signal.GO_FLAT

    def test_zero_return_holds(self):
        signal_fn = make_momentum_signal(window_minutes=3)
        closes = [100.0, 100.0, 100.0, 100.0]  # 收益率恰好为 0
        bars = [_make_bar(i, c) for i, c in enumerate(closes)]

        assert signal_fn(bars) == Signal.HOLD

    def test_insufficient_bars_holds(self):
        signal_fn = make_momentum_signal(window_minutes=30)
        bars = [_make_bar(i, 100.0) for i in range(5)]

        assert signal_fn(bars) == Signal.HOLD

    def test_does_not_open_short_position(self):
        """基线三明确不做空——负收益只触发 GO_FLAT（平仓/空仓），不会产生做空信号。"""
        signal_fn = make_momentum_signal(window_minutes=3)
        closes = [100.0, 100.0, 100.0, 50.0]
        bars = [_make_bar(i, c) for i, c in enumerate(closes)]

        signal = signal_fn(bars)

        assert signal == Signal.GO_FLAT
        assert signal != Signal.GO_LONG

    def test_full_backtest_with_momentum_signal(self):
        """端到端：动量信号接入 run_signal_backtest 能正常产出交易记录。"""
        closes = [100.0] * 5 + [120.0] * 5 + [90.0] * 5
        bars = [_make_bar(i, c) for i, c in enumerate(closes)]

        result = run_signal_backtest(
            symbol="BTCUSDT",
            baseline_name="momentum_reversal",
            bars=bars,
            funding_payments=[],
            signal_fn=make_momentum_signal(window_minutes=3),
            assumptions=CostAssumptions(),
        )

        assert isinstance(result, BacktestResult)
        # 价格序列中有明显涨跌，预期至少产生一次交易。
        assert result.trade_count >= 1

    def test_default_momentum_signal_importable(self):
        bars = [_make_bar(i, 100.0 + i) for i in range(40)]
        result = momentum_signal(bars)
        assert result in (Signal.HOLD, Signal.GO_LONG, Signal.GO_FLAT)
