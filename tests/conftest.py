"""pytest 全局配置。

隔离原则：
- 默认把 TB_TEST_MODE 置为 1（若调用方未显式指定），保证任何测试都不会真发 Resend/Telegram。
- 需要验证「真实发送路径」的用例（如 test_own_health 的双通道直发，靠 monkeypatch 掉了
  ds.tg_call / _send_email）必须显式清掉本变量，用 @pytest.mark.real_send 或直接
  monkeypatch.delenv("TB_TEST_MODE", raising=False)。
"""
from __future__ import annotations

import os

import pytest


def pytest_configure(config):
    os.environ.setdefault("TB_TEST_MODE", "1")


@pytest.fixture
def no_test_mode(monkeypatch):
    """给需要走真实发送分支的用例用：临时清掉 TB_TEST_MODE。"""
    monkeypatch.delenv("TB_TEST_MODE", raising=False)
    yield
