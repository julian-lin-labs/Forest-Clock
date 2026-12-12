"""阶段 5 子项 1：部署正式化（systemd 模板/安装脚本/Docker 路径/#install-service 同步）。"""
from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

import ui.dashboard_server as ds

REPO = Path(__file__).resolve().parents[1]
TEMPLATE = REPO / "deploy" / "forest-clock-dashboard.service"


def test_service_template_and_code_generator_in_sync():
    tpl = TEMPLATE.read_text(encoding="utf-8")
    code = ds._service_unit_text(REPO / "src" / "ui" / "dashboard_server.py", "/usr/bin/python3", 8765)
    for needle in ("Restart=always", "RestartSec=5", "StandardOutput=journal",
                   "StandardError=journal", "EnvironmentFile=-%h/.config/forest-clock/dashboard.env",
                   "EnvironmentFile=-%h/.config/hermes-mail.env", "WantedBy=default.target"):
        assert needle in tpl, needle
        assert needle in code, needle
    assert "__REPO__" in tpl and str(REPO) not in tpl.split("ExecStart=")[1].splitlines()[0]


def test_deploy_artifacts_have_no_secrets():
    for rel in ("deploy/forest-clock-dashboard.service", "deploy/dashboard.env.example",
                "deploy/install-systemd.sh", "Dockerfile", "docker-compose.yml"):
        text = (REPO / rel).read_text(encoding="utf-8")
        for pat in ("0x15a4" "F009", "0x04889" "bbf", "0xf517" "639a", "8500" "09128@qq.com",
                    "smtp" ".qq.com", "fe8d" "714c", "ghp_", "sk-"):
            assert pat not in text, (rel, pat)
    env_example = (REPO / "deploy" / "dashboard.env.example").read_text(encoding="utf-8")
    assert "TB_WHALE_ADDRESS=\n" in env_example
    assert "TRADINGBOX_DISABLE_BINANCE_FALLBACK=1" in env_example


def test_install_script_dry_run_renders_unit():
    r = subprocess.run(["bash", str(REPO / "deploy" / "install-systemd.sh"), "--dry-run"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert f"WorkingDirectory={REPO}" in r.stdout
    assert f"ExecStart=/usr/bin/python3 {REPO}/src/ui/dashboard_server.py --port 8765" in r.stdout
    assert "Restart=always" in r.stdout


def test_docker_path_optional_and_readonly_port():
    data = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
    svc = data["services"]["forest-clock"]
    assert svc["ports"] == ["127.0.0.1:8765:8765"]
    assert svc["volumes"] == ["./data/dashboard:/app/data/dashboard"]
    assert svc["restart"] == "unless-stopped"
    dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim" in dockerfile
    assert "/api/health" in dockerfile and "VOLUME" in dockerfile


def test_gitignore_covers_local_env_file():
    gi = (REPO / ".gitignore").read_text(encoding="utf-8")
    assert "deploy/dashboard.env" in gi
