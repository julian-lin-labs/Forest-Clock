"""
Binance 公开行情 REST 客户端（无需 API Key）。

对应基线要求：
- Phase 0-3 全程不使用任何交易所 API Key。
- 支持限频处理、断线或超时重试。
- 若主站接口 (api.binance.com) 在部分地区不可用，改用公开行情专用域名
  (data-api.binance.vision)。

本模块只负责"发请求、处理限频与重试"，不负责解析业务字段或写存储——
那些逻辑在 src/ingest/klines.py 等上层模块中实现，保持单一职责。
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request
import json
from dataclasses import dataclass
from typing import Any

# 公开行情专用域名优先；如不可用可切换到 api.binance.com（见基线 Phase 1 备注）。
DEFAULT_BASE_URLS = (
    "https://data-api.binance.vision",
    "https://api.binance.com",
)

USER_AGENT = "tradingbox-ingest/0.0 (public-data-only; no-api-key)"


class BinancePublicAPIError(RuntimeError):
    """Binance 公开接口返回非预期结果（HTTP 错误或限频触发）时抛出。"""


class RateLimitExceeded(BinancePublicAPIError):
    """触发限频（HTTP 429 或 418）时抛出，携带建议的重试等待秒数。"""

    def __init__(self, message: str, retry_after_seconds: float):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


@dataclass
class RetryConfig:
    """重试策略配置。"""

    max_retries: int = 5
    base_backoff_seconds: float = 1.0
    max_backoff_seconds: float = 60.0
    request_timeout_seconds: float = 15.0


class BinancePublicClient:
    """Binance 公开市场数据 REST 客户端。

    只封装 GET 请求、限频感知与指数退避重试；不持有任何密钥，
    因为公开行情接口（klines / premiumIndex / openInterest 等）
    均不需要签名或 API Key。
    """

    def __init__(
        self,
        base_urls: tuple[str, ...] = DEFAULT_BASE_URLS,
        retry_config: RetryConfig | None = None,
        sleep_fn=time.sleep,
    ):
        if not base_urls:
            raise ValueError("base_urls 不能为空")
        self._base_urls = base_urls
        self._retry_config = retry_config or RetryConfig()
        self._sleep_fn = sleep_fn

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """对给定 path 发起 GET 请求，自动在多个 base_url 间按需切换并重试。

        Args:
            path: API 路径，如 "/api/v3/klines"。
            params: 查询参数字典。

        Returns:
            解析后的 JSON 响应（通常是 list 或 dict）。

        Raises:
            BinancePublicAPIError: 所有 base_url 均重试耗尽后仍失败。
        """
        last_error: Exception | None = None
        for base_url in self._base_urls:
            try:
                return self._get_with_retry(base_url, path, params)
            except BinancePublicAPIError as exc:
                last_error = exc
                continue
        raise BinancePublicAPIError(
            f"所有候选域名均请求失败（最后一次错误：{last_error}）"
        ) from last_error

    def _get_with_retry(
        self, base_url: str, path: str, params: dict[str, Any] | None
    ) -> Any:
        query = "&".join(f"{k}={v}" for k, v in (params or {}).items())
        url = f"{base_url}{path}" + (f"?{query}" if query else "")

        attempt = 0
        while True:
            try:
                return self._do_request(url)
            except RateLimitExceeded as exc:
                attempt += 1
                if attempt > self._retry_config.max_retries:
                    raise
                wait_seconds = min(
                    exc.retry_after_seconds, self._retry_config.max_backoff_seconds
                )
                self._sleep_fn(wait_seconds)
            except BinancePublicAPIError:
                attempt += 1
                if attempt > self._retry_config.max_retries:
                    raise
                backoff = min(
                    self._retry_config.base_backoff_seconds * (2 ** (attempt - 1)),
                    self._retry_config.max_backoff_seconds,
                )
                self._sleep_fn(backoff)

    def _do_request(self, url: str) -> Any:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(
                request, timeout=self._retry_config.request_timeout_seconds
            ) as response:
                body = response.read()
                return json.loads(body)
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 418):
                retry_after = float(exc.headers.get("Retry-After", "5"))
                raise RateLimitExceeded(
                    f"触发限频：HTTP {exc.code}，建议等待 {retry_after} 秒", retry_after
                ) from exc
            raise BinancePublicAPIError(
                f"HTTP 错误 {exc.code}：{exc.reason}（url={url}）"
            ) from exc
        except urllib.error.URLError as exc:
            raise BinancePublicAPIError(
                f"网络错误：{exc.reason}（url={url}）"
            ) from exc
        except (TimeoutError, json.JSONDecodeError) as exc:
            raise BinancePublicAPIError(
                f"请求超时或响应解析失败：{exc}（url={url}）"
            ) from exc
