"""共享行情客户端（BinancePublicClient）三条路径单元测试。

不发起真实网络请求：通过 monkeypatch 替换底层 urlopen，验证
- 主站成功：只请求 primary，不碰 fallback；
- 主站失败：回退到 api.binance.com；
- 禁用回退（TRADINGBOX_DISABLE_BINANCE_FALLBACK=1）：只请求 primary，失败不回退。
"""
from __future__ import annotations

import json
import urllib.error

import pytest

import ingest.binance_client as mod
from ingest.binance_client import BinancePublicClient, BinancePublicAPIError


class _Resp:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b'{"ok": true}'


def _patch_urlopen(monkeypatch, responses):
    """responses: 按顺序返回的响应/异常列表。"""
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _Resp()

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    return calls


def test_primary_success_does_not_use_fallback(monkeypatch):
    calls = _patch_urlopen(monkeypatch, [_Resp()])
    client = BinancePublicClient(base_urls=("https://data-api.binance.vision", "https://api.binance.com"))
    assert client.get("/api/v3/ping") == {"ok": True}
    assert calls[0].startswith("https://data-api.binance.vision")
    assert len(calls) == 1


def test_primary_failure_falls_back_to_api(monkeypatch):
    calls = _patch_urlopen(
        monkeypatch,
        [urllib.error.URLError("primary down"), _Resp()],
    )
    client = BinancePublicClient(
        base_urls=("https://data-api.binance.vision", "https://api.binance.com"),
        retry_config=__import__("ingest.binance_client", fromlist=["RetryConfig"]).RetryConfig(
            max_retries=0, base_backoff_seconds=0.01
        ),
    )
    assert client.get("/api/v3/ping") == {"ok": True}
    assert calls[0].startswith("https://data-api.binance.vision")
    assert calls[1].startswith("https://api.binance.com")
    assert len(calls) == 2


def test_disable_fallback_env_only_uses_primary(monkeypatch):
    monkeypatch.setenv("TRADINGBOX_DISABLE_BINANCE_FALLBACK", "1")
    calls = _patch_urlopen(
        monkeypatch,
        [urllib.error.URLError("primary down")] * 20,
    )
    client = BinancePublicClient()
    with pytest.raises(BinancePublicAPIError):
        client.get("/api/v3/ping")
    # 禁用回退后只对 primary 发请求（内部可能重试），绝不碰 api.binance.com
    assert calls, "应至少对 primary 发一次请求"
    assert all("data-api.binance.vision" in c for c in calls), calls
    assert all("api.binance.com" not in c for c in calls), calls
