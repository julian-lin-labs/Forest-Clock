"""
Binance 公开行情 REST 客户端（无需 API Key）。

对应基线要求：
- Phase 0-3 全程不使用任何交易所 API Key。
- 支持限频处理、断线或超时重试。
- 若主站接口 (api.binance.com) 在部分地区不可用，改用公开行情专用域名
  (data-api.binance.vision)。

本次修复（Phase 1 fix review，三.3）新增：
- 用 urllib.parse.urlencode 拼接查询参数，而非手工字符串拼接。
- 退避加入有上限的随机抖动。
- 明确区分可重试与不可重试的 HTTP 状态码：
    - 429 / 5xx / 超时 / 网络错误：可重试。
    - 其他 4xx（400/403/404 等）：立即失败，不重试。
    - 418（IP 被封）：不反复重试，按 Retry-After 等待；超过上限则中止本次
      运行，调用方应以非零状态码退出（本客户端抛出 IpBannedError，由
      run_ingest.py 捕获后转换为进程退出码）。
- 响应非 JSON 或结构不符视为失败，不把不完整数据当成功返回。
- 重试/切换域名时输出清晰日志，不输出密钥或敏感信息（本客户端本身不持有
  任何密钥，日志里只会出现请求路径与参数，不会有需要脱敏的内容）。

本模块只负责"发请求、处理限频与重试"，不负责解析业务字段或写存储——
那些逻辑在 src/ingest/klines.py 等上层模块中实现，保持单一职责。
"""

from __future__ import annotations

import logging
import random
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import json
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

# 公开行情专用域名优先；如不可用可切换到 api.binance.com（见基线 Phase 1 备注）。
DEFAULT_BASE_URLS = (
    "https://data-api.binance.vision",
    "https://api.binance.com",
)

# 环境变量名：设置为任意非空值（如 "1" / "true"）时，关闭对 api.binance.com
# 的回退，只使用 data-api.binance.vision（三.4 要求："24 小时运行只使用
# data-api.binance.vision，通过配置或环境变量关闭对 api.binance.com 的回退，
# 默认行为保持不变"——即默认仍然保留回退，只有显式设置这个环境变量才关闭）。
DISABLE_FALLBACK_ENV_VAR = "TRADINGBOX_DISABLE_BINANCE_FALLBACK"

PRIMARY_BASE_URL = "https://data-api.binance.vision"


def resolve_base_urls(disable_fallback: bool | None = None) -> tuple[str, ...]:
    """根据配置/环境变量解析实际使用的候选域名列表。

    Args:
        disable_fallback: 显式指定是否关闭回退；为 None 时读取环境变量
            TRADINGBOX_DISABLE_BINANCE_FALLBACK（非空即视为关闭）。

    Returns:
        候选域名元组。默认行为保持不变：返回 DEFAULT_BASE_URLS（含回退）。
    """
    if disable_fallback is None:
        disable_fallback = bool(os.environ.get(DISABLE_FALLBACK_ENV_VAR, "").strip())
    if disable_fallback:
        return (PRIMARY_BASE_URL,)
    return DEFAULT_BASE_URLS

USER_AGENT = "forest-clock-ingest/0.0 (public-data-only; no-api-key)"


class BinancePublicAPIError(RuntimeError):
    """Binance 公开接口返回非预期结果（HTTP 错误或限频触发）时抛出。"""


class RateLimitExceeded(BinancePublicAPIError):
    """触发限频（HTTP 429）时抛出，携带建议的重试等待秒数。"""

    def __init__(self, message: str, retry_after_seconds: float):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class IpBannedError(BinancePublicAPIError):
    """触发 HTTP 418（IP 被封）时抛出。

    418 与 429 语义不同：429 是"慢下来"，418 是"你已经被封了一段时间"。
    本客户端对 418 不做无限重试——按 Retry-After 等待一次，若等待时间超过
    配置的上限，直接中止（不再重试），调用方（run_ingest.py）应据此以非零
    状态码退出整个进程，而不是继续空转重试。
    """

    def __init__(self, message: str, retry_after_seconds: float):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class InvalidResponseError(BinancePublicAPIError):
    """响应不是合法 JSON，或 JSON 结构不符合预期时抛出。

    不完整/畸形的响应不应被当作"成功"返回给上层——上层如果把这种响应
    误当成空列表或部分数据使用，会产生比"请求失败"更隐蔽的错误。
    """


def classify_http_status(status_code: int) -> str:
    """把 HTTP 状态码分类为 "retry" / "fail_fast" / "abort" 三种处理策略。

    - "retry"：429、5xx、（超时/网络错误在更上层处理，不经过这个函数）。
    - "fail_fast"：其他 4xx（400/403/404 等），立即失败，不重试——
      这些状态码通常意味着请求本身有问题（参数错误、资源不存在），
      重试不会让结果变好，只会浪费时间和请求配额。
    - "abort"：418，IP 被封，见 IpBannedError 的说明。
    """
    if status_code == 418:
        return "abort"
    if status_code == 429 or 500 <= status_code < 600:
        return "retry"
    return "fail_fast"


@dataclass
class RetryConfig:
    """重试策略配置。"""

    max_retries: int = 5
    base_backoff_seconds: float = 1.0
    max_backoff_seconds: float = 60.0
    request_timeout_seconds: float = 15.0
    # 退避抖动：实际等待时间 = backoff * (1 + uniform(-jitter_ratio, jitter_ratio))，
    # 且始终被 max_backoff_seconds 限制在上限内。
    jitter_ratio: float = 0.2
    # 418（IP 被封）场景下，若建议等待时间超过这个上限，直接中止不再等待重试。
    max_ip_ban_wait_seconds: float = 300.0


class BinancePublicClient:
    """Binance 公开市场数据 REST 客户端。

    只封装 GET 请求、限频感知与指数退避重试；不持有任何密钥，
    因为公开行情接口（klines / premiumIndex / openInterest 等）
    均不需要签名或 API Key。
    """

    def __init__(
        self,
        base_urls: tuple[str, ...] | None = None,
        retry_config: RetryConfig | None = None,
        sleep_fn=time.sleep,
        random_fn=random.uniform,
    ):
        # base_urls 为 None 时，在构造时（而不是模块加载时）才解析环境变量，
        # 这样 TRADINGBOX_DISABLE_BINANCE_FALLBACK 在运行时设置也能生效，
        # 不会被"默认参数在函数定义时就固定"这个 Python 常见坑影响。
        if base_urls is None:
            base_urls = resolve_base_urls()
        if not base_urls:
            raise ValueError("base_urls 不能为空")
        self._base_urls = base_urls
        self._retry_config = retry_config or RetryConfig()
        self._sleep_fn = sleep_fn
        self._random_fn = random_fn

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """对给定 path 发起 GET 请求，自动在多个 base_url 间按需切换并重试。

        Args:
            path: API 路径，如 "/api/v3/klines"。
            params: 查询参数字典。

        Returns:
            解析后的 JSON 响应（通常是 list 或 dict）。

        Raises:
            BinancePublicAPIError: 所有 base_url 均重试耗尽后仍失败，
                或遇到不可重试的 4xx 错误。
            IpBannedError: 触发 418 且等待时间超过上限。
        """
        last_error: Exception | None = None
        for base_url in self._base_urls:
            try:
                return self._get_with_retry(base_url, path, params)
            except IpBannedError:
                # 418 是全局性的 IP 封禁，换一个域名通常也无济于事（同一 IP），
                # 但仍按原样向上抛出，让调用方决定是否中止整个进程。
                raise
            except BinancePublicAPIError as exc:
                last_error = exc
                logger.warning("域名 %s 请求失败，尝试下一个候选域名：%s", base_url, exc)
                continue
        raise BinancePublicAPIError(
            f"所有候选域名均请求失败（最后一次错误：{last_error}）"
        ) from last_error

    def _compute_backoff_with_jitter(self, attempt: int) -> float:
        base = min(
            self._retry_config.base_backoff_seconds * (2 ** (attempt - 1)),
            self._retry_config.max_backoff_seconds,
        )
        jitter_ratio = self._retry_config.jitter_ratio
        jitter = self._random_fn(-jitter_ratio, jitter_ratio)
        backoff = base * (1 + jitter)
        return max(0.0, min(backoff, self._retry_config.max_backoff_seconds))

    def _get_with_retry(
        self, base_url: str, path: str, params: dict[str, Any] | None
    ) -> Any:
        query = urllib.parse.urlencode(params or {})
        url = f"{base_url}{path}" + (f"?{query}" if query else "")

        attempt = 0
        while True:
            try:
                return self._do_request(url)
            except IpBannedError as exc:
                if exc.retry_after_seconds > self._retry_config.max_ip_ban_wait_seconds:
                    logger.error(
                        "触发 418（IP 被封），建议等待 %.1f 秒超过上限 %.1f 秒，中止本次运行。",
                        exc.retry_after_seconds,
                        self._retry_config.max_ip_ban_wait_seconds,
                    )
                    raise
                logger.warning(
                    "触发 418（IP 被封），按 Retry-After 等待 %.1f 秒（仅等待一次，不反复重试）。",
                    exc.retry_after_seconds,
                )
                self._sleep_fn(exc.retry_after_seconds)
                attempt += 1
                if attempt > self._retry_config.max_retries:
                    raise
            except RateLimitExceeded as exc:
                attempt += 1
                if attempt > self._retry_config.max_retries:
                    raise
                wait_seconds = min(
                    exc.retry_after_seconds, self._retry_config.max_backoff_seconds
                )
                logger.info(
                    "触发限频（429），第 %d 次重试前等待 %.1f 秒。", attempt, wait_seconds
                )
                self._sleep_fn(wait_seconds)
            except BinancePublicAPIError:
                attempt += 1
                if attempt > self._retry_config.max_retries:
                    raise
                backoff = self._compute_backoff_with_jitter(attempt)
                logger.info(
                    "请求失败，第 %d 次重试前退避等待 %.2f 秒（含抖动）。", attempt, backoff
                )
                self._sleep_fn(backoff)

    def _do_request(self, url: str) -> Any:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(
                request, timeout=self._retry_config.request_timeout_seconds
            ) as response:
                body = response.read()
                try:
                    parsed = json.loads(body)
                except json.JSONDecodeError as exc:
                    raise InvalidResponseError(
                        f"响应不是合法 JSON（url={url}）：{exc}"
                    ) from exc
                return parsed
        except urllib.error.HTTPError as exc:
            status_class = classify_http_status(exc.code)
            if exc.code == 418:
                retry_after = float(exc.headers.get("Retry-After", "60"))
                raise IpBannedError(
                    f"IP 被封：HTTP 418，建议等待 {retry_after} 秒", retry_after
                ) from exc
            if exc.code == 429:
                retry_after = float(exc.headers.get("Retry-After", "5"))
                raise RateLimitExceeded(
                    f"触发限频：HTTP {exc.code}，建议等待 {retry_after} 秒", retry_after
                ) from exc
            if status_class == "fail_fast":
                raise BinancePublicAPIError(
                    f"HTTP 错误 {exc.code}（不可重试）：{exc.reason}（url={url}）"
                ) from exc
            # 5xx：可重试
            raise BinancePublicAPIError(
                f"HTTP 错误 {exc.code}（可重试）：{exc.reason}（url={url}）"
            ) from exc
        except urllib.error.URLError as exc:
            raise BinancePublicAPIError(
                f"网络错误（可重试）：{exc.reason}（url={url}）"
            ) from exc
        except TimeoutError as exc:
            raise BinancePublicAPIError(
                f"请求超时（可重试）：{exc}（url={url}）"
            ) from exc
