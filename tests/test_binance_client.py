"""
BinancePublicClient 限频与重试逻辑单元测试。

本测试不发起真实网络请求：通过依赖注入替换底层 urlopen 行为来验证
重试状态机本身的正确性（这是测试客户端的退避/重试逻辑，而不是用假数据
冒充"采集到了真实行情"——真实网络连通性由 test_ingest_integration.py 验证）。
"""

from __future__ import annotations

import json
import urllib.error

import pytest

from ingest.binance_client import (
    BinancePublicAPIError,
    BinancePublicClient,
    RateLimitExceeded,
    RetryConfig,
)


class _FakeHTTPError(urllib.error.HTTPError):
    def __init__(self, code: int, retry_after: str | None = None):
        headers = {}
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        super().__init__("http://fake", code, "fake reason", headers, None)


def test_successful_request_returns_parsed_json(monkeypatch):
    """正常请求应返回解析后的 JSON 数据，且不触发任何重试/sleep。"""
    sleeps: list[float] = []

    class _FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps([{"symbol": "BTCUSDT"}]).encode()

    def fake_urlopen(request, timeout):
        return _FakeResponse()

    import ingest.binance_client as mod

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)

    client = BinancePublicClient(sleep_fn=lambda s: sleeps.append(s))
    result = client.get("/api/v3/klines", {"symbol": "BTCUSDT"})

    assert result == [{"symbol": "BTCUSDT"}]
    assert sleeps == []


def test_rate_limit_triggers_retry_then_succeeds(monkeypatch):
    """触发限频（HTTP 429）后应退避等待，并在下次重试时成功返回。"""
    sleeps: list[float] = []
    call_count = {"n": 0}

    class _FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"ok": True}).encode()

    def fake_urlopen(request, timeout):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise _FakeHTTPError(429, retry_after="2")
        return _FakeResponse()

    import ingest.binance_client as mod

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)

    client = BinancePublicClient(
        base_urls=("https://fake.example",),
        sleep_fn=lambda s: sleeps.append(s),
    )
    result = client.get("/api/v3/klines")

    assert result == {"ok": True}
    assert sleeps == [2.0]  # 按 Retry-After 建议等待了一次
    assert call_count["n"] == 2


def test_exhausts_retries_raises(monkeypatch):
    """持续失败超过 max_retries 后，应抛出 BinancePublicAPIError。"""

    def fake_urlopen(request, timeout):
        raise _FakeHTTPError(500)

    import ingest.binance_client as mod

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)

    client = BinancePublicClient(
        base_urls=("https://fake.example",),
        retry_config=RetryConfig(max_retries=2, base_backoff_seconds=0.01),
        sleep_fn=lambda s: None,
    )

    with pytest.raises(BinancePublicAPIError):
        client.get("/api/v3/klines")


def test_falls_back_to_second_base_url_on_total_failure(monkeypatch):
    """第一个 base_url 彻底失败后，应尝试第二个候选域名。"""
    attempts: list[str] = []

    class _FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"ok": True}).encode()

    def fake_urlopen(request, timeout):
        attempts.append(request.full_url)
        if "primary" in request.full_url:
            raise _FakeHTTPError(500)
        return _FakeResponse()

    import ingest.binance_client as mod

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)

    client = BinancePublicClient(
        base_urls=("https://primary.example", "https://secondary.example"),
        retry_config=RetryConfig(max_retries=0, base_backoff_seconds=0.01),
        sleep_fn=lambda s: None,
    )
    result = client.get("/api/v3/klines")

    assert result == {"ok": True}
    assert any("secondary" in a for a in attempts)
