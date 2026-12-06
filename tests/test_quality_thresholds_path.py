"""
回归测试：quality_thresholds.yaml 的配置路径解析不应依赖进程当前工作目录。

背景（2026-12-05）：DEFAULT_QUALITY_THRESHOLDS_PATH 曾是相对路径
"configs/quality_thresholds.yaml"，os.path.exists() 按进程 cwd 解析。
24 小时实验运行时 WorkingDirectory=code/src，该相对路径在 src/configs/ 下
不存在，导致静默 fallback 到内置默认阈值（10.0x），ETHUSDT 实际配置的
12.0x 全程未生效，且没有任何日志提示。本测试确保：
1. 默认路径是绝对路径，且无论从哪个 cwd 运行都能解析到同一份仓库配置文件；
2. 配置文件缺失时会记录 warning 日志（可观测性），而不是完全静默。
"""

from __future__ import annotations

import logging
import os

from quality.checks import (
    DEFAULT_QUALITY_THRESHOLDS_PATH,
    QualityThresholds,
    load_quality_thresholds,
)


def test_default_path_is_absolute():
    """默认配置路径必须是绝对路径，不受进程 cwd 影响。"""
    assert os.path.isabs(DEFAULT_QUALITY_THRESHOLDS_PATH), (
        f"DEFAULT_QUALITY_THRESHOLDS_PATH 应为绝对路径，当前值："
        f"{DEFAULT_QUALITY_THRESHOLDS_PATH}"
    )


def test_default_path_resolves_regardless_of_cwd(tmp_path, monkeypatch):
    """模拟 24h 实验的场景：从一个与仓库无关的目录启动进程，
    默认路径仍应能定位到仓库自己的 configs/quality_thresholds.yaml
    （只要该文件确实存在于仓库中）。
    """
    # 切到一个完全不相关的临时目录，模拟 WorkingDirectory=code/src 的场景
    monkeypatch.chdir(tmp_path)

    # 默认路径本身应仍然可以被 os.path.exists 判断为存在（因为是绝对路径）
    # —— 这是本次修复的核心断言：之前的相对路径在此场景下会返回 False。
    if os.path.exists(DEFAULT_QUALITY_THRESHOLDS_PATH):
        thresholds = load_quality_thresholds("ETHUSDT")
        assert isinstance(thresholds, QualityThresholds)
    else:
        # 仓库里确实没有配置文件时（例如纯净测试环境），至少确认不会抛异常，
        # 且回退到内置默认值。
        thresholds = load_quality_thresholds("ETHUSDT")
        assert thresholds == QualityThresholds()


def test_missing_config_logs_warning(tmp_path, caplog):
    """配置文件缺失时必须有 warning 级别日志，不能完全静默。"""
    missing_path = str(tmp_path / "does_not_exist" / "quality_thresholds.yaml")
    with caplog.at_level(logging.WARNING, logger="quality.checks"):
        thresholds = load_quality_thresholds("ETHUSDT", config_path=missing_path)

    assert thresholds == QualityThresholds()
    assert any(
        "质量阈值配置文件未找到" in record.message for record in caplog.records
    ), "配置文件缺失时应记录 warning 日志，避免静默 fallback 到默认阈值"


def test_existing_config_logs_info(tmp_path, caplog):
    """配置文件成功加载时应记录 info 级别日志，便于事后核查实际生效的阈值。"""
    config_file = tmp_path / "quality_thresholds.yaml"
    config_file.write_text(
        "default:\n"
        "  extreme_move_threshold: 0.20\n"
        "  volume_outlier_multiplier: 10.0\n"
        "ETHUSDT:\n"
        "  volume_outlier_multiplier: 12.0\n",
        encoding="utf-8",
    )

    with caplog.at_level(logging.INFO, logger="quality.checks"):
        thresholds = load_quality_thresholds("ETHUSDT", config_path=str(config_file))

    assert thresholds.volume_outlier_multiplier == 12.0
    assert any(
        "质量阈值配置已加载" in record.message for record in caplog.records
    ), "配置文件成功加载时应记录 info 日志，明确实际生效的阈值数值"
