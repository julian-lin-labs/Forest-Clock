"""Forest Clock pytest isolation.

所有测试会话自动进入 TB_TEST_MODE=1 隔离模式：
- 邮件（Resend/SMTP）不真发，只标记为测试抑制，保邮件额度。
- 电报/其他通道在测试期内同样应走假桩，避免假数据真推送。
生产环境不受影响（本 fixture 仅在 pytest 进程内设置环境变量，会话结束恢复）。
"""
import os
import pytest

_ORIGINAL_TB_TEST_MODE = os.environ.get("TB_TEST_MODE")


@pytest.fixture(autouse=True, scope="session")
def _tb_test_isolation():
    os.environ["TB_TEST_MODE"] = "1"
    yield
    if _ORIGINAL_TB_TEST_MODE is None:
        os.environ.pop("TB_TEST_MODE", None)
    else:
        os.environ["TB_TEST_MODE"] = _ORIGINAL_TB_TEST_MODE
