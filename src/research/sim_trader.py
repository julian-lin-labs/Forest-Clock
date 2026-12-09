from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.binance_market import BinanceMarketClient
from research.risk_budget import compute_recommended_leverage


DEFAULT_CNY_PER_USD = 7.25
DEFAULT_STATE_PATH = Path("data/sim_engine_state.json")


@dataclass
class FxRateState:
    cny_per_usdt: float = DEFAULT_CNY_PER_USD
    fetched_date_utc: str = ""
    source: str = "default_fallback"


@dataclass
class TradeAdvice:
    horizon: str  # "short_term" | "long_term"
    symbol: str
    side: str  # "long" | "flat"
    entry_price: float
    exit_target_price: float
    stop_loss_price: float
    suggested_leverage: float
    allocated_usdt: float
    estimated_cost_rate: float
    timing_note: str
    reasons: list[str] = field(default_factory=list)


@dataclass
class SimPosition:
    pos_id: str
    symbol: str
    horizon: str
    side: str
    entry_price: float
    exit_target_price: float
    stop_loss_price: float
    margin_usdt: float
    notional_usdt: float
    leverage: float
    estimated_cost_rate: float
    opened_at: str
    status: str = "open"  # "open" | "closed"
    exit_price: float | None = None
    closed_at: str | None = None
    realized_pnl_usdt: float = 0.0
    close_reason: str = ""


@dataclass
class LearnedExperience:
    version: int = 1
    updated_at: str = ""
    sample_count: int = 0
    win_rate: float = 0.0
    total_realized_usdt: float = 0.0
    short_entry_pullback_pct: float = 0.004
    long_entry_pullback_pct: float = 0.015
    stop_loss_multiplier: float = 1.0
    summary_notes: list[str] = field(default_factory=list)


def convert_capital_to_usdt(amount: float, currency: str, cny_per_usdt: float) -> float:
    amt = max(0.0, float(amount))
    curr = (currency or "USDT").strip().upper()
    if curr in ("CNY", "RMB"):
        rate = cny_per_usdt if cny_per_usdt > 0 else DEFAULT_CNY_PER_USD
        return round(amt / rate, 4)
    return round(amt, 4)


class DailyFxProvider:
    """每日拉取一次 CNY -> USDT 参考汇率（低频、带缓存与兜底）。"""

    def __init__(self, timeout: float = 5.0) -> None:
        self.timeout = timeout

    def get_cny_per_usdt(self, state: FxRateState, now_utc: datetime | None = None) -> FxRateState:
        now = now_utc or datetime.now(timezone.utc)
        today_str = now.strftime("%Y-%m-%d")
        if state.fetched_date_utc == today_str and state.cny_per_usdt > 0:
            return state

        urls = [
            "https://open.er-api.com/v6/latest/USD",
            "https://api.exchangerate-api.com/v4/latest/USD",
        ]
        for url in urls:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "ForestClock-V1.1/1.0"})
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                rates = payload.get("rates") or {}
                cny_rate = float(rates.get("CNY") or 0.0)
                if cny_rate > 1.0:
                    return FxRateState(
                        cny_per_usdt=round(cny_rate, 4),
                        fetched_date_utc=today_str,
                        source=f"daily_fx({url.split('/')[2]})",
                    )
            except (urllib.error.URLError, TimeoutError, ValueError, KeyError, json.JSONDecodeError):
                continue

        fallback_rate = state.cny_per_usdt if state.cny_per_usdt > 0 else DEFAULT_CNY_PER_USD
        return FxRateState(
            cny_per_usdt=fallback_rate,
            fetched_date_utc=today_str,
            source="cached_or_default_fallback",
        )


class AutonomousSimEngine:
    """低载高效型自动模拟操盘与经验沉淀引擎。"""

    def __init__(
        self,
        market_client: BinanceMarketClient,
        state_path: Path = DEFAULT_STATE_PATH,
        initial_capital: float = 10000.0,
        currency: str = "USDT",
        dd_budget: float = 0.02,
        auto_trade_enabled: bool = True,
    ) -> None:
        self.market = market_client
        self.state_path = Path(state_path)
        self.fx_provider = DailyFxProvider()
        self.fx_state = FxRateState()
        self.currency = (currency or "USDT").strip().upper()
        self.raw_capital = max(100.0, float(initial_capital))
        self.dd_budget = max(0.005, min(0.20, float(dd_budget)))
        self.auto_trade_enabled = bool(auto_trade_enabled)

        self.positions: list[SimPosition] = []
        self.equity_curve: list[dict[str, Any]] = []
        self.experience = LearnedExperience(
            updated_at=datetime.now(timezone.utc).isoformat(),
            summary_notes=["初始规则已加载，等待累计平仓样本后自动复盘沉淀。"],
        )
        self._load_state()

    def _load_state(self) -> None:
        if not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data.get("fx_state"), dict):
                self.fx_state = FxRateState(**data["fx_state"])
            self.currency = str(data.get("currency", self.currency))
            self.raw_capital = float(data.get("raw_capital", self.raw_capital))
            self.dd_budget = float(data.get("dd_budget", self.dd_budget))
            self.auto_trade_enabled = bool(data.get("auto_trade_enabled", self.auto_trade_enabled))
            self.positions = [SimPosition(**p) for p in data.get("positions", [])[-200:]]
            self.equity_curve = list(data.get("equity_curve", []))[-300:]
            if isinstance(data.get("experience"), dict):
                self.experience = LearnedExperience(**data["experience"])
        except Exception:
            pass

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "fx_state": asdict(self.fx_state),
                "currency": self.currency,
                "raw_capital": self.raw_capital,
                "dd_budget": self.dd_budget,
                "auto_trade_enabled": self.auto_trade_enabled,
                "positions": [asdict(p) for p in self.positions[-200:]],
                "equity_curve": self.equity_curve[-300:],
                "experience": asdict(self.experience),
            }
            self.state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def update_config(
        self,
        capital: float | None = None,
        currency: str | None = None,
        dd_budget: float | None = None,
        auto_trade_enabled: bool | None = None,
    ) -> None:
        if capital is not None and float(capital) > 0:
            self.raw_capital = float(capital)
        if currency is not None and str(currency).strip().upper() in ("USDT", "CNY", "RMB"):
            self.currency = "CNY" if str(currency).strip().upper() in ("CNY", "RMB") else "USDT"
        if dd_budget is not None:
            self.dd_budget = max(0.005, min(0.20, float(dd_budget)))
        if auto_trade_enabled is not None:
            self.auto_trade_enabled = bool(auto_trade_enabled)
        self._save_state()

    def principal_usdt(self) -> float:
        self.fx_state = self.fx_provider.get_cny_per_usdt(self.fx_state)
        return convert_capital_to_usdt(self.raw_capital, self.currency, self.fx_state.cny_per_usdt)

    def build_advices(
        self, symbol: str, current_price: float, closes_1m: list[float], closes_1h: list[float]
    ) -> list[TradeAdvice]:
        sym = symbol.strip().upper()
        base_usdt = self.principal_usdt()
        short_alloc = round(base_usdt * 0.25, 2)
        long_alloc = round(base_usdt * 0.45, 2)

        avg_1m = sum(closes_1m[-20:]) / max(1, len(closes_1m[-20:]))
        avg_1h = sum(closes_1h[-24:]) / max(1, len(closes_1h[-24:]))

        s_pull = self.experience.short_entry_pullback_pct
        s_entry = round(min(current_price, avg_1m * (1.0 - s_pull * 0.5)), 4)
        s_stop = round(s_entry * (1.0 - 0.012 * self.experience.stop_loss_multiplier), 4)
        s_target = round(s_entry * 1.018, 4)
        s_plan = compute_recommended_leverage(
            entry_price=s_entry,
            stop_loss_price=s_stop,
            horizon="short_medium",
            account_equity=max(100.0, short_alloc),
            max_drawdown_pct=self.dd_budget,
        )
        s_side = "long" if current_price >= avg_1m * 0.992 else "flat"
        short_adv = TradeAdvice(
            horizon="short_term",
            symbol=sym,
            side=s_side,
            entry_price=s_entry,
            exit_target_price=s_target,
            stop_loss_price=s_stop,
            suggested_leverage=max(1.0, min(5.0, float(s_plan.recommended_leverage) or 1.0)),
            allocated_usdt=short_alloc,
            estimated_cost_rate=float(s_plan.estimated_cost_rate),
            timing_note="现价回踩1m均线附近分批入手，触及短线目标价或止损线自动出手",
            reasons=[
                f"1m均线参考 {round(avg_1m, 4)}，当前价格 {round(current_price, 4)}",
                f"已应用经验参数：短线回踩阈值 {s_pull*100:.2f}%，止损系数 {self.experience.stop_loss_multiplier:.2f}x",
                "已计入四项交易摩擦成本并按回撤预算约束杠杆",
            ],
        )

        l_pull = self.experience.long_entry_pullback_pct
        l_entry = round(min(current_price, avg_1h * (1.0 - l_pull * 0.4)), 4)
        l_stop = round(l_entry * (1.0 - 0.035 * self.experience.stop_loss_multiplier), 4)
        l_target = round(l_entry * 1.065, 4)
        l_plan = compute_recommended_leverage(
            entry_price=l_entry,
            stop_loss_price=l_stop,
            horizon="long_term",
            account_equity=max(100.0, long_alloc),
            max_drawdown_pct=self.dd_budget,
        )
        l_side = "long" if current_price >= avg_1h * 0.975 else "flat"
        long_adv = TradeAdvice(
            horizon="long_term",
            symbol=sym,
            side=l_side,
            entry_price=l_entry,
            exit_target_price=l_target,
            stop_loss_price=l_stop,
            suggested_leverage=max(1.0, min(3.0, float(l_plan.recommended_leverage) or 1.0)),
            allocated_usdt=long_alloc,
            estimated_cost_rate=float(l_plan.estimated_cost_rate),
            timing_note="处于1h趋势区间内按低吸节奏建仓，到达长线目标位或跌破长线止损位出手",
            reasons=[
                f"1h均线参考 {round(avg_1h, 4)}，长线趋势看多阈值已核验",
                f"已应用长线低吸阈值 {l_pull*100:.2f}% 与统一 USDT 资金分配",
            ],
        )
        return [short_adv, long_adv]

    def step_cycle(self, symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT")) -> dict[str, Any]:
        """执行一轮低载刷新：取行情 -> 更新模拟持仓/自动买卖 -> 记录USDT净值 -> 按需复盘沉淀。"""
        now_iso = datetime.now(timezone.utc).isoformat()
        principal = self.principal_usdt()

        latest_prices: dict[str, float] = {}
        advices_by_symbol: dict[str, list[dict[str, Any]]] = {}

        for sym in symbols:
            s = sym.strip().upper()
            ticker = self.market.get_ticker(s)
            px = float(ticker.price)
            latest_prices[s] = px

            bars_1m = self.market.get_klines(s, "1m", limit=40)
            bars_1h = self.market.get_klines(s, "1h", limit=40)
            closes_1m = [b.close for b in bars_1m] or [px]
            closes_1h = [b.close for b in bars_1h] or [px]

            advs = self.build_advices(s, px, closes_1m, closes_1h)
            advices_by_symbol[s] = [asdict(a) for a in advs]

            for pos in self.positions:
                if pos.status == "open" and pos.symbol == s:
                    if px >= pos.exit_target_price:
                        # 长线仓位最短持有 15 天锁定：未满 15 天不因短线波动提前止盈
                        if pos.horizon == "long_term" and pos.opened_at:
                            try:
                                opened_dt = datetime.fromisoformat(pos.opened_at.replace("Z", "+00:00"))
                                hold_h = (datetime.now(timezone.utc) - opened_dt).total_seconds() / 3600.0
                                if hold_h < 15 * 24:
                                    continue  # 15 天未满，不提前止盈
                            except Exception:
                                pass
                        self._close_position(pos, px, now_iso, "达到建议出手目标价（自动止盈）")
                    elif px <= pos.stop_loss_price:
                        self._close_position(pos, px, now_iso, "触发失效止损价（自动止损）")

            if self.auto_trade_enabled:
                for adv in advs:
                    has_open = any(
                        p.status == "open" and p.symbol == s and p.horizon == adv.horizon
                        for p in self.positions
                    )
                    if adv.side == "long" and not has_open and px <= adv.entry_price * 1.003:
                        margin = round(min(adv.allocated_usdt, principal * 0.35), 2)
                        if margin >= 10.0:
                            lev = adv.suggested_leverage
                            self.positions.append(
                                SimPosition(
                                    pos_id=f"sim_{s[:3].lower()}_{adv.horizon[:2]}_{int(datetime.now(timezone.utc).timestamp()*1000)%1000000}",
                                    symbol=s,
                                    horizon=adv.horizon,
                                    side="long",
                                    entry_price=px,
                                    exit_target_price=adv.exit_target_price,
                                    stop_loss_price=adv.stop_loss_price,
                                    margin_usdt=margin,
                                    notional_usdt=round(margin * lev, 2),
                                    leverage=lev,
                                    estimated_cost_rate=adv.estimated_cost_rate,
                                    opened_at=now_iso,
                                )
                            )

        realized_usdt = round(sum(p.realized_pnl_usdt for p in self.positions if p.status == "closed"), 4)
        unrealized_usdt = 0.0
        open_positions_out: list[dict[str, Any]] = []
        for p in self.positions:
            if p.status == "open":
                cur_px = latest_prices.get(p.symbol, p.entry_price)
                gross_pnl = (cur_px - p.entry_price) / max(1e-9, p.entry_price) * p.notional_usdt
                cost_est = p.notional_usdt * p.estimated_cost_rate
                flt_pnl = round(gross_pnl - cost_est, 4)
                unrealized_usdt += flt_pnl
                d = asdict(p)
                d["current_price"] = cur_px
                d["unrealized_pnl_usdt"] = flt_pnl
                open_positions_out.append(d)

        unrealized_usdt = round(unrealized_usdt, 4)
        total_equity_usdt = round(principal + realized_usdt + unrealized_usdt, 4)

        self.equity_curve.append(
            {
                "time": now_iso,
                "equity_usdt": total_equity_usdt,
                "realized_pnl_usdt": realized_usdt,
                "unrealized_pnl_usdt": unrealized_usdt,
            }
        )
        if len(self.equity_curve) > 300:
            self.equity_curve = self.equity_curve[-300:]

        closed_list = [p for p in self.positions if p.status == "closed"]
        if len(closed_list) >= 3 and len(closed_list) % 3 == 0 and self.experience.sample_count != len(closed_list):
            self._consolidate_experience(closed_list, now_iso)

        self._save_state()

        return {
            "timestamp": now_iso,
            "currency": self.currency,
            "raw_capital": self.raw_capital,
            "principal_usdt": principal,
            "fx_rate": asdict(self.fx_state),
            "auto_trade_enabled": self.auto_trade_enabled,
            "prices": latest_prices,
            "advices": advices_by_symbol,
            "open_positions": open_positions_out,
            "closed_trades": [asdict(p) for p in closed_list[-30:]],
            "summary_usdt": {
                "realized_pnl_usdt": realized_usdt,
                "unrealized_pnl_usdt": unrealized_usdt,
                "net_pnl_usdt": round(realized_usdt + unrealized_usdt, 4),
                "total_equity_usdt": total_equity_usdt,
                "closed_count": len(closed_list),
            },
            "equity_curve": self.equity_curve[-120:],
            "experience": asdict(self.experience),
        }

    def _close_position(self, pos: SimPosition, exit_price: float, now_iso: str, reason: str) -> None:
        gross_pnl = (exit_price - pos.entry_price) / max(1e-9, pos.entry_price) * pos.notional_usdt
        cost_usdt = pos.notional_usdt * pos.estimated_cost_rate
        net_pnl = round(gross_pnl - cost_usdt, 4)
        pos.status = "closed"
        pos.exit_price = exit_price
        pos.closed_at = now_iso
        pos.realized_pnl_usdt = net_pnl
        pos.close_reason = reason

    def _consolidate_experience(self, closed_list: list[SimPosition], now_iso: str) -> None:
        wins = sum(1 for p in closed_list if p.realized_pnl_usdt > 0)
        total_pnl = round(sum(p.realized_pnl_usdt for p in closed_list), 4)
        win_rate = round(wins / max(1, len(closed_list)), 4)

        if win_rate < 0.45:
            self.experience.short_entry_pullback_pct = round(min(0.012, self.experience.short_entry_pullback_pct + 0.001), 4)
            self.experience.stop_loss_multiplier = round(min(1.35, self.experience.stop_loss_multiplier + 0.05), 2)
            note = f"第 {self.experience.version + 1} 次复盘：胜率 {win_rate*100:.1f}% 偏低，已适度提高回踩门槛与止损缓冲。"
        else:
            self.experience.long_entry_pullback_pct = round(max(0.008, self.experience.long_entry_pullback_pct - 0.001), 4)
            self.experience.stop_loss_multiplier = round(max(0.85, self.experience.stop_loss_multiplier - 0.02), 2)
            note = f"第 {self.experience.version + 1} 次复盘：胜率 {win_rate*100:.1f}% 稳健，已微调长线低吸阈值并沉淀进判断参数。"

        self.experience.version += 1
        self.experience.updated_at = now_iso
        self.experience.sample_count = len(closed_list)
        self.experience.win_rate = win_rate
        self.experience.total_realized_usdt = total_pnl
        self.experience.summary_notes = (self.experience.summary_notes + [note])[-10:]