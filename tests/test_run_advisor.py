"""
run_advisor.py CLI 测试：advise/settle 两个子命令，端到端走真实 StorageLayer +
AdviceLedger（用 tmp_path 隔离，不碰真实数据）。

同时覆盖 ledger.py 死代码清理后的行为不变性（命中止损时归因仍正确为
stopped_out，未命中止损时归因为 direction_wrong）。
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone

from common.schema import AssetClass, CryptoOhlcv1m, QualityFlag
from research.ledger import AdviceLedger
from research.value_signals import build_long_term_value_advice
from run_advisor import main
from storage.layered_storage import StorageLayer


def _utc(*args, **kwargs) -> datetime:
    return datetime(*args, tzinfo=timezone.utc, **kwargs)


def _make_raw_bar(minute_offset: int, close: float, ingested_at: datetime, base: datetime) -> CryptoOhlcv1m:
    et = base + timedelta(minutes=minute_offset)
    return CryptoOhlcv1m(
        event_time=et, exchange_time=et, received_at=et, available_at=et,
        ingested_at=ingested_at, asset_class=AssetClass.CRYPTO, symbol="BTCUSDT",
        source="binance_public", open=close, high=close, low=close, close=close,
        volume=1.0, quote_volume=close, trade_count=1, quality_flag=QualityFlag.OK,
    )


def _seed_clean_data(data_root: str, base: datetime, n_bars: int = 200) -> None:
    storage = StorageLayer(data_root=data_root)
    bars = [
        _make_raw_bar(i, 100.0 - i * 0.1, ingested_at=base + timedelta(minutes=5), base=base)
        for i in range(n_bars)
    ]
    storage.write_raw_ohlcv(bars)
    # 按日期分区物化（n_bars=200分钟，全部落在同一天内）
    date_str = base.date().isoformat()
    storage.materialize_clean_ohlcv("BTCUSDT", date_str)


class TestAdviseCommand:
    """advise 子命令：生成建议卡并记账。"""

    def test_advise_runs_and_exits_zero(self, tmp_path, capsys):
        data_root = str(tmp_path / "data")
        ledger_path = str(tmp_path / "ledger.duckdb")
        base = _utc(2026, 12, 2, 0, 0, 0)
        _seed_clean_data(data_root, base, n_bars=150)

        as_of = (base + timedelta(minutes=149)).isoformat()
        exit_code = main([
            "advise", "--symbol", "BTCUSDT", "--data-root", data_root,
            "--ledger-path", ledger_path, "--as-of", as_of,
        ])

        assert exit_code == 0
        captured = capsys.readouterr()
        assert "长线价值建议" in captured.out
        assert "短中线趋势建议" in captured.out
        assert "已记账" in captured.out

    def test_advise_insufficient_data_returns_error_exit_code(self, tmp_path, capsys):
        data_root = str(tmp_path / "data_empty")
        ledger_path = str(tmp_path / "ledger.duckdb")

        exit_code = main([
            "advise", "--symbol", "BTCUSDT", "--data-root", data_root, "--ledger-path", ledger_path,
        ])

        assert exit_code == 1
        captured = capsys.readouterr()
        assert "没有足够的" in captured.err


class TestSettleCommand:
    """settle 子命令：用真实历史时间差做到期对账，而不是用同一时刻的"现价"。"""

    def test_settle_with_manual_exit_price(self, tmp_path, capsys):
        data_root = str(tmp_path / "data")
        ledger_path = str(tmp_path / "ledger.duckdb")
        base = _utc(2026, 12, 2, 0, 0, 0)
        _seed_clean_data(data_root, base, n_bars=150)

        advise_exit_code = main([
            "advise", "--symbol", "BTCUSDT", "--data-root", data_root, "--ledger-path", ledger_path,
            "--as-of", (base + timedelta(minutes=10)).isoformat(),
        ])
        assert advise_exit_code == 0
        captured = capsys.readouterr()

        # 从输出里提取第一个 advice_id（长线建议）
        advice_id = None
        for line in captured.out.splitlines():
            if "已记账，advice_id=" in line:
                advice_id = line.split("advice_id=")[-1].strip()
                break
        assert advice_id is not None

        settle_exit_code = main([
            "settle", "--advice-id", advice_id, "--data-root", data_root, "--ledger-path", ledger_path,
            "--settle-at", (base + timedelta(minutes=149)).isoformat(),
            "--exit-price", "90.0",
        ])

        assert settle_exit_code == 0
        settle_captured = capsys.readouterr()
        assert "到期对账结果" in settle_captured.out
        assert "归因" in settle_captured.out

    def test_settle_auto_fetches_different_price_than_advice_time(self, tmp_path, capsys):
        """核心验证：结算价来自比建议时点更晚的真实历史数据，不等于建议时的现价
        （这是修复此前演示脚本"结算价=现价"局限的关键点）。"""
        data_root = str(tmp_path / "data")
        ledger_path = str(tmp_path / "ledger.duckdb")
        base = _utc(2026, 12, 2, 0, 0, 0)
        _seed_clean_data(data_root, base, n_bars=150)

        as_of = base + timedelta(minutes=10)
        advise_price_at_as_of = 100.0 - 10 * 0.1  # 99.0，根据 _seed_clean_data 的构造规则

        main([
            "advise", "--symbol", "BTCUSDT", "--data-root", data_root, "--ledger-path", ledger_path,
            "--as-of", as_of.isoformat(),
        ])
        captured = capsys.readouterr()
        advice_id = next(
            line.split("advice_id=")[-1].strip()
            for line in captured.out.splitlines() if "已记账，advice_id=" in line
        )

        settle_at = base + timedelta(minutes=149)  # 远晚于建议时点
        exit_code = main([
            "settle", "--advice-id", advice_id, "--data-root", data_root, "--ledger-path", ledger_path,
            "--settle-at", settle_at.isoformat(), "--symbol", "BTCUSDT",
        ])

        assert exit_code == 0
        settle_captured = capsys.readouterr()
        assert "自动从历史数据取得结算价" in settle_captured.out
        # 结算价应该是149分钟处的收盘价（100.0 - 149*0.1 = 85.1），明显不同于建议时的现价（99.0）。
        expected_settle_price = 100.0 - 149 * 0.1
        assert f"{expected_settle_price:.6f}" in settle_captured.out

    def test_settle_missing_advice_id_returns_error(self, tmp_path, capsys):
        ledger_path = str(tmp_path / "ledger.duckdb")
        AdviceLedger(db_path=ledger_path)  # 初始化空账本

        exit_code = main([
            "settle", "--advice-id", "adv_does_not_exist", "--data-root", str(tmp_path / "data"),
            "--ledger-path", ledger_path, "--settle-at", "2026-12-03T00:00:00", "--exit-price", "100.0",
        ])

        assert exit_code == 1
        captured = capsys.readouterr()
        assert "advice_id not found" in captured.err


class TestLedgerAttributionAfterDeadCodeCleanup:
    """验证 ledger.py 清理死代码（冗余赋值）后，归因结果行为不变。"""

    def test_stopped_out_attribution_still_correct(self, tmp_path):
        ledger = AdviceLedger(db_path=str(tmp_path / "ledger.duckdb"))
        t0 = _utc(2026, 12, 1, 0, 0, 0)
        card = build_long_term_value_advice(
            symbol="BTCUSDT", closes=[100.0 - i * 0.5 for i in range(80)],
            funding_rates=[0.0], as_of=t0, lookback_bars=90,
        )
        aid = ledger.record_advice(card=card, leverage=1.0, notional=1000.0)

        # 用明显低于止损价的 exit_price 触发 stopped_out 分支。
        summary = ledger.settle_advice(
            advice_id=aid, exit_price=card.stop_loss * 0.9, settled_at=t0 + timedelta(hours=8),
        )

        assert summary.hit_stop is True
        assert summary.attribution == "stopped_out"

    def test_direction_wrong_when_not_hitting_stop(self, tmp_path):
        ledger = AdviceLedger(db_path=str(tmp_path / "ledger.duckdb"))
        t0 = _utc(2026, 12, 1, 0, 0, 0)
        card = build_long_term_value_advice(
            symbol="BTCUSDT", closes=[100.0 - i * 0.5 for i in range(80)],
            funding_rates=[0.0], as_of=t0, lookback_bars=90,
        )
        aid = ledger.record_advice(card=card, leverage=1.0, notional=1000.0)

        # exit_price 略低于 entry 但未触及止损，应归因为 direction_wrong。
        slightly_below_entry = card.entry_high * 0.999
        assert slightly_below_entry > card.stop_loss  # 确认未触及止损
        # 修正（2026-12-06，手工复算后发现本测试原断言错误，非产品代码问题）：
        # ledger.settle_advice 用的 entry_price 是 (entry_low+entry_high)/2 的均价，
        # 不是 entry_high 本身。本场景 entry_low < entry_high（因为 vol 不为零），
        # 均价低于 entry_high，所以 exit_price=entry_high*0.999 相对均价反而是
        # 上涨的（gross_pnl 为正、约+4.02），走的是 net_pnl>0 分支，而不是
        # gross_pnl<=0 的止损/方向判断分支。扣除四项成本后 net_pnl 仍为正
        # （约+2.62）但未达到目标价区间，真实归因应为 under_target_move，
        # 不是 direction_wrong——已用独立计算验证（见 commit message）。
        summary = ledger.settle_advice(
            advice_id=aid, exit_price=slightly_below_entry, settled_at=t0 + timedelta(hours=8),
        )

        assert summary.hit_stop is False
        assert summary.attribution == "under_target_move"
        assert summary.net_pnl > 0  # 验证确实是净盈利但未达标，而非方向错误

    def test_direction_wrong_when_exit_below_entry_price_average(self, tmp_path):
        """真正的 direction_wrong 场景：exit_price 低于账本记录的入场均价
        （(entry_low+entry_high)/2，不是 entry_high），且未触及止损。"""
        ledger = AdviceLedger(db_path=str(tmp_path / "ledger.duckdb"))
        t0 = _utc(2026, 12, 1, 0, 0, 0)
        card = build_long_term_value_advice(
            symbol="BTCUSDT", closes=[100.0 - i * 0.5 for i in range(80)],
            funding_rates=[0.0], as_of=t0, lookback_bars=90,
        )
        aid = ledger.record_advice(card=card, leverage=1.0, notional=1000.0)

        entry_price_avg = (card.entry_low + card.entry_high) / 2.0
        exit_price = entry_price_avg * 0.95  # 明确低于均价，制造真实的方向错误
        assert exit_price > card.stop_loss  # 确认未触及止损，隔离出纯粹的方向判断分支

        summary = ledger.settle_advice(advice_id=aid, exit_price=exit_price, settled_at=t0 + timedelta(hours=8))

        assert summary.hit_stop is False
        assert summary.gross_pnl < 0
        assert summary.attribution == "direction_wrong"
