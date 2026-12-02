"""
真实网络集成测试：对 Binance 公开接口发起真实请求，验证采集器端到端可用。

与其他测试文件不同，本文件会发起真实的外部网络请求（连接 data-api.binance.vision
或 api.binance.com），用于验证"真实可运行"而非纯逻辑正确性。

默认不随 `pytest` 全量运行（通过 pytest.ini 的 -m 过滤，或在网络不可用的
CI/沙箱环境中会被跳过并给出清晰原因），避免网络环境问题导致误报基础测试失败。

显式运行本文件：
    pytest tests/test_ingest_integration.py -v -m integration

对应基线 Phase 1 验收标准："连续运行 24 小时无人工干预"等真实环境验证，
应通过实际调用 src/run_ingest.py 的 CLI 来做，而不仅是这里的单次抽样测试；
本测试只负责确认"采集链路本身是通的"。
"""

from __future__ import annotations

import socket

import pytest

from ingest.binance_client import BinancePublicClient
from ingest.klines import KlineIngestor

pytestmark = pytest.mark.integration


def _network_available(host: str = "data-api.binance.vision", timeout: float = 3.0) -> bool:
    try:
        socket.create_connection((host, 443), timeout=timeout).close()
        return True
    except OSError:
        return False


@pytest.fixture(scope="module", autouse=True)
def _skip_if_offline():
    if not _network_available():
        pytest.skip("无法连接 Binance 公开行情域名，跳过真实网络集成测试（环境无外网访问）。")


class TestRealKlineFetch:
    def test_fetch_recent_btcusdt_klines(self):
        """真实请求 BTCUSDT 最近若干条 1 分钟 K 线，验证字段完整且时间单调。"""
        ingestor = KlineIngestor()
        records = ingestor.fetch_klines("BTCUSDT", limit=10)

        assert len(records) > 0
        for r in records:
            assert r.symbol == "BTCUSDT"
            assert r.close > 0
            assert r.available_at >= r.event_time or r.available_at == r.event_time

        event_times = [r.event_time for r in records]
        assert event_times == sorted(event_times)

    def test_fetch_recent_ethusdt_klines(self):
        ingestor = KlineIngestor()
        records = ingestor.fetch_klines("ETHUSDT", limit=10)
        assert len(records) > 0
        assert all(r.symbol == "ETHUSDT" for r in records)
