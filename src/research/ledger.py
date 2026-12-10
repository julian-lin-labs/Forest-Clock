from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import duckdb

# 对接说明（V1.1-A，2026-12-06）：同 risk_budget.py——costs.py 本身不改动，
# CostConfig/estimate_round_trip_cost_rate 走适配层；import 路径改为仓库
# 统一风格（不带 src. 前缀）。
from research.costs_v1_1a_adapter import CostConfig, estimate_round_trip_cost_rate
from research.value_signals import AdviceCard

AttributionReason = Literal[
    "direction_wrong",
    "under_target_move",
    "eroded_by_costs",
    "target_hit_net_profit",
    "stopped_out",
]


@dataclass(frozen=True)
class SettlementSummary:
    advice_id: str
    symbol: str
    side: str
    entry_price: float
    exit_price: float
    leverage: float
    gross_pnl: float
    total_cost: float
    net_pnl: float
    hit_target: bool
    hit_stop: bool
    attribution: AttributionReason
    notes: str


@dataclass(frozen=True)
class PerformanceReview:
    """账本绩效复盘汇总（原则 6：绩效复盘闭环）。"""
    total: int
    settled: int
    open: int
    wins: int                      # 净盈亏 > 0 的已结算建议数
    win_rate: float | None         # 已结算中的胜率
    total_net_pnl: float
    total_gross_pnl: float
    total_cost: float
    avg_net_pnl: float | None
    profit_factor: float | None    # 总盈利 / 总亏损（绝对值）
    by_attribution: dict[str, int] = field(default_factory=dict)
    by_symbol: dict[str, dict] = field(default_factory=dict)
    by_side: dict[str, dict] = field(default_factory=dict)


class AdviceLedger:
    """本地 DuckDB 预判复盘账本：留痕建议、到期自动对账与归因。"""

    def __init__(self, db_path: str | Path = "data/research_ledger.duckdb") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.db_path))

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS advice_ledger (
                    advice_id VARCHAR PRIMARY KEY,
                    symbol VARCHAR NOT NULL,
                    horizon VARCHAR NOT NULL,
                    side VARCHAR NOT NULL,
                    as_of TIMESTAMP WITH TIME ZONE NOT NULL,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    entry_low DOUBLE NOT NULL,
                    entry_high DOUBLE NOT NULL,
                    target_low DOUBLE NOT NULL,
                    target_high DOUBLE NOT NULL,
                    stop_loss DOUBLE NOT NULL,
                    leverage DOUBLE NOT NULL,
                    notional DOUBLE NOT NULL,
                    confidence DOUBLE NOT NULL,
                    model_version VARCHAR NOT NULL,
                    reasons_json VARCHAR NOT NULL,
                    status VARCHAR NOT NULL,
                    settled_at TIMESTAMP WITH TIME ZONE,
                    exit_price DOUBLE,
                    gross_pnl DOUBLE,
                    total_cost DOUBLE,
                    net_pnl DOUBLE,
                    attribution VARCHAR,
                    settlement_notes VARCHAR
                )
                """
            )

    @staticmethod
    def _ensure_utc(dt: datetime) -> datetime:
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def record_advice(
        self,
        card: AdviceCard,
        leverage: float,
        notional: float = 1000.0,
        advice_id: str | None = None,
    ) -> str:
        aid = advice_id or f"adv_{uuid.uuid4().hex[:12]}"
        as_of_utc = self._ensure_utc(card.as_of)
        now_utc = datetime.now(timezone.utc)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO advice_ledger (
                    advice_id, symbol, horizon, side, as_of, created_at,
                    entry_low, entry_high, target_low, target_high, stop_loss,
                    leverage, notional, confidence, model_version, reasons_json, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')
                """,
                [
                    aid,
                    card.symbol,
                    card.horizon,
                    card.side,
                    as_of_utc,
                    now_utc,
                    card.entry_low,
                    card.entry_high,
                    card.target_low,
                    card.target_high,
                    card.stop_loss,
                    leverage,
                    notional,
                    card.confidence,
                    card.model_version,
                    json.dumps(card.reasons, ensure_ascii=False),
                ],
            )
        return aid

    def settle_advice(
        self,
        advice_id: str,
        exit_price: float,
        settled_at: datetime,
        holding_hours: float = 24.0,
        funding_rate_per_8h: float = 0.0,
        cost_config: CostConfig | None = None,
    ) -> SettlementSummary:
        settled_utc = self._ensure_utc(settled_at)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT symbol, side, entry_low, entry_high, target_low, stop_loss, leverage, notional
                FROM advice_ledger WHERE advice_id = ?
                """,
                [advice_id],
            ).fetchone()
            if row is None:
                raise KeyError(f"advice_id not found: {advice_id}")

            symbol, side, entry_low, entry_high, target_low, stop_loss, leverage, notional = row
            entry_price = (float(entry_low) + float(entry_high)) / 2.0
            if entry_price <= 0:
                raise ValueError("invalid entry_price in ledger")

            if side == "flat":
                gross_pnl = 0.0
                total_cost = 0.0
                net_pnl = 0.0
                hit_target = False
                hit_stop = False
                attribution: AttributionReason = "under_target_move"
                notes = "观望仓位，无交易发生"
            else:
                effective_notional = float(notional) * float(leverage)
                price_ret = (float(exit_price) - entry_price) / entry_price
                gross_pnl = effective_notional * price_ret

                cfg = cost_config or CostConfig()
                cost_rate = estimate_round_trip_cost_rate(
                    config=cfg,
                    holding_hours=holding_hours,
                    funding_rate_per_8h=funding_rate_per_8h,
                )
                total_cost = effective_notional * cost_rate
                net_pnl = gross_pnl - total_cost

                hit_target = float(exit_price) >= float(target_low)
                hit_stop = float(exit_price) <= float(stop_loss)

                if gross_pnl <= 0:
                    # 清理冗余赋值（2026-12-06 代码审查发现）：原代码先赋值一个不在
                    # AttributionReason 合法枚举里的中间字符串 "hit_stop"，再立刻
                    # 被下面的判断覆盖，从未真正对外暴露，纯属死代码。直接三元表达。
                    attribution = "stopped_out" if hit_stop else "direction_wrong"
                    notes = f"毛收益为负（{gross_pnl:.4f}），判定为方向或止损触发偏差"
                elif net_pnl > 0 and hit_target:
                    attribution = "target_hit_net_profit"
                    notes = f"触及目标区间且扣4项成本后净盈利（{net_pnl:.4f}）"
                elif net_pnl <= 0:
                    attribution = "eroded_by_costs"
                    notes = (
                        f"毛收益为正（{gross_pnl:.4f}）但被4项摩擦成本（{total_cost:.4f}）"
                        f"侵蚀，净收益={net_pnl:.4f}"
                    )
                else:
                    attribution = "under_target_move"
                    notes = f"净收益为正（{net_pnl:.4f}）但未达到目标区间下限"

            conn.execute(
                """
                UPDATE advice_ledger
                SET status = 'settled',
                    settled_at = ?,
                    exit_price = ?,
                    gross_pnl = ?,
                    total_cost = ?,
                    net_pnl = ?,
                    attribution = ?,
                    settlement_notes = ?
                WHERE advice_id = ?
                """,
                [
                    settled_utc,
                    float(exit_price),
                    gross_pnl,
                    total_cost,
                    net_pnl,
                    attribution,
                    notes,
                    advice_id,
                ],
            )

        return SettlementSummary(
            advice_id=advice_id,
            symbol=symbol,
            side=side,
            entry_price=entry_price,
            exit_price=float(exit_price),
            leverage=float(leverage),
            gross_pnl=gross_pnl,
            total_cost=total_cost,
            net_pnl=net_pnl,
            hit_target=hit_target,
            hit_stop=hit_stop,
            attribution=attribution,
            notes=notes,
        )

    def performance_review(self) -> PerformanceReview:
        """从账本汇总绩效表现（原则 6 闭环：复盘）。按整体/品种/方向/归因拆解。"""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT symbol, side, status, gross_pnl, total_cost, net_pnl, attribution
                FROM advice_ledger
                """
            ).fetchall()

        total = len(rows)
        settled_rows = [r for r in rows if r[2] == "settled"]
        settled = len(settled_rows)
        open_rows = total - settled

        def _acc(sel):
            syms: dict[str, dict] = {}
            for r in sel:
                key = r[0]
                d = syms.setdefault(key, {"n": 0, "wins": 0, "net_pnl": 0.0})
                d["n"] += 1
                if r[5] is not None and r[5] > 0:
                    d["wins"] += 1
                d["net_pnl"] += float(r[5] or 0.0)
            return syms

        wins = sum(1 for r in settled_rows if r[5] is not None and r[5] > 0)
        total_net = sum(float(r[5] or 0.0) for r in settled_rows)
        total_gross = sum(float(r[3] or 0.0) for r in settled_rows)
        total_cost = sum(float(r[4] or 0.0) for r in settled_rows)
        gains = sum(float(r[5]) for r in settled_rows if r[5] is not None and r[5] > 0)
        losses = abs(sum(float(r[5]) for r in settled_rows if r[5] is not None and r[5] < 0))

        by_attr: dict[str, int] = {}
        for r in settled_rows:
            if r[6]:
                by_attr[r[6]] = by_attr.get(r[6], 0) + 1

        by_side: dict[str, dict] = {}
        for r in settled_rows:
            d = by_side.setdefault(r[1], {"n": 0, "wins": 0, "net_pnl": 0.0})
            d["n"] += 1
            if r[5] is not None and r[5] > 0:
                d["wins"] += 1
            d["net_pnl"] += float(r[5] or 0.0)

        return PerformanceReview(
            total=total,
            settled=settled,
            open=open_rows,
            wins=wins,
            win_rate=(wins / settled) if settled else None,
            total_net_pnl=total_net,
            total_gross_pnl=total_gross,
            total_cost=total_cost,
            avg_net_pnl=(total_net / settled) if settled else None,
            profit_factor=(gains / losses) if losses > 0 else None,
            by_attribution=by_attr,
            by_symbol=_acc(settled_rows),
            by_side=by_side,
        )