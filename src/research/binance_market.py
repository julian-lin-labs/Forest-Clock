from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ingest.binance_client import BinancePublicClient

# 统一域名与回退口径：由 ingest.binance_client.BinancePublicClient 负责
# data-api.binance.vision 主站 + api.binance.com 回退，
# TRADINGBOX_DISABLE_BINANCE_FALLBACK 为任意非空值时只使用主站。
BINANCE_PRIMARY = "https://data-api.binance.vision"
BINANCE_FALLBACK = "https://api.binance.com"
BINANCE_REST_BASE = BINANCE_PRIMARY  # 兼容旧引用

INTERVAL_ALIASES: dict[str, str] = {
    "s": "1s",
    "1s": "1s",
    "m": "1m",
    "1m": "1m",
    "5m": "5m",
    "15m": "15m",
    "h": "1h",
    "1h": "1h",
    "4h": "4h",
    "d": "1d",
    "1d": "1d",
    "w": "1w",
    "1w": "1w",
}

SUPPORTED_INTERVALS: list[str] = ["1s", "1m", "5m", "15m", "1h", "4h", "1d", "1w"]

_BINANCE_INTERVAL = {"1s": "1s", "1m": "1m", "5m": "5m", "15m": "15m",
                     "1h": "1h", "4h": "4h", "1d": "1d", "1w": "1w"}


@dataclass
class KlineBar:
    open_time_ms: int
    close_time_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    quote_volume: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "open_time_ms": self.open_time_ms,
            "close_time_ms": self.close_time_ms,
            "open_time": datetime.fromtimestamp(self.open_time_ms / 1000.0, tz=timezone.utc).isoformat(),
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "quote_volume": self.quote_volume,
        }


@dataclass
class TickerSnapshot:
    symbol: str
    price: float
    price_change_pct_24h: float
    high_24h: float
    low_24h: float
    quote_volume_24h: float
    updated_at: str
    source: str = "binance_public"

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "price": self.price,
            "price_change_pct_24h": self.price_change_pct_24h,
            "high_24h": self.high_24h,
            "low_24h": self.low_24h,
            "quote_volume_24h": self.quote_volume_24h,
            "updated_at": self.updated_at,
            "source": self.source,
        }


class BinanceMarketClient:
    """免 Key 币安公开行情与多周期 K 线客户端（委托共享客户端 BinancePublicClient）。

    实现已统一到 src/ingest/binance_client.py：data-api.binance.vision 主站 +
    api.binance.com 回退，TRADINGBOX_DISABLE_BINANCE_FALLBACK 控制是否回退，
    带 429/5xx 退避重试与 418 IpBannedError。本类不再另起一套 HTTP 实现，
    只保留对上层的封装对象（TickerSnapshot / KlineBar）与缓存兜底语义。
    """

    def __init__(self, timeout: float = 6.0, cache_ttl_sec: float = 1.5) -> None:
        self.timeout = timeout
        self.cache_ttl_sec = cache_ttl_sec
        self._client = BinancePublicClient(
            retry_config=None,  # 使用 BinancePublicClient 默认重试策略
        )
        self._ticker_cache: dict[str, tuple[float, TickerSnapshot]] = {}
        self._klines_cache: dict[tuple[str, str, int], tuple[float, list[KlineBar]]] = {}

    def _map_interval(self, interval: str) -> str:
        key = (interval or "1m").strip().lower()
        if key not in INTERVAL_ALIASES:
            raise ValueError(
                f"不支持的K线周期: {interval}，可选: {', '.join(SUPPORTED_INTERVALS)}"
            )
        return INTERVAL_ALIASES[key]

    def get_ticker(self, symbol: str) -> TickerSnapshot:
        sym = symbol.strip().upper()
        now = time.time()
        cached = self._ticker_cache.get(sym)
        if cached and (now - cached[0]) <= self.cache_ttl_sec:
            return cached[1]

        try:
            data = self._client.get("/api/v3/ticker/24hr", {"symbol": sym})
            snap = TickerSnapshot(
                symbol=sym,
                price=float(data["lastPrice"]),
                price_change_pct_24h=float(data["priceChangePercent"]),
                high_24h=float(data["highPrice"]),
                low_24h=float(data["lowPrice"]),
                quote_volume_24h=float(data["quoteVolume"]),
                updated_at=datetime.now(timezone.utc).isoformat(),
                source="binance_public",
            )
            self._ticker_cache[sym] = (now, snap)
            return snap
        except Exception as exc:
            if cached:
                stale = cached[1]
                return TickerSnapshot(
                    symbol=stale.symbol,
                    price=stale.price,
                    price_change_pct_24h=stale.price_change_pct_24h,
                    high_24h=stale.high_24h,
                    low_24h=stale.low_24h,
                    quote_volume_24h=stale.quote_volume_24h,
                    updated_at=stale.updated_at,
                    source=f"cached_fallback({type(exc).__name__})",
                )
            raise RuntimeError(f"获取 {sym} 实时行情失败: {exc}") from exc

    def get_klines(self, symbol: str, interval: str = "1m", limit: int = 120) -> list[KlineBar]:
        sym = symbol.strip().upper()
        tf = self._map_interval(interval)
        safe_limit = max(10, min(int(limit), 500))
        cache_key = (sym, tf, safe_limit)
        now = time.time()

        cached = self._klines_cache.get(cache_key)
        if cached and (now - cached[0]) <= self.cache_ttl_sec:
            return cached[1]

        try:
            rows = self._client.get(
                "/api/v3/klines",
                {"symbol": sym, "interval": tf, "limit": safe_limit},
            )
            bars: list[KlineBar] = []
            for r in rows:
                bars.append(
                    KlineBar(
                        open_time_ms=int(r[0]),
                        open=float(r[1]),
                        high=float(r[2]),
                        low=float(r[3]),
                        close=float(r[4]),
                        volume=float(r[5]),
                        close_time_ms=int(r[6]),
                        quote_volume=float(r[7]),
                    )
                )
            self._klines_cache[cache_key] = (now, bars)
            return bars
        except Exception as exc:
            if cached:
                return cached[1]
            raise RuntimeError(f"获取 {sym} {tf} K线失败: {exc}") from exc
