"""Native GTK tests for per-driver delegation wiring and MainWindow hooks."""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from types import SimpleNamespace

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from helios.backend.delegation_broker import DelegationBroker  # noqa: E402
from helios.backend.process.cli_driver import ClaudeCliDriver  # noqa: E402
from helios.backend.process.codex_app_driver import CodexAppServerDriver  # noqa: E402
from helios.backend.process.codex_driver import CodexCliDriver  # noqa: E402
from helios.backend.process.gemini_driver import GeminiCliDriver  # noqa: E402
from helios.backend.process.kimi_driver import KimiAcpDriver  # noqa: E402
from helios.backend.process.muse_driver import MuseServeDriver  # noqa: E402
from helios.backend.process.openrouter_driver import OpenRouterDriver  # noqa: E402
from helios.main_window import MainWindow  # noqa: E402
from tests.test_delegation_broker import _FakeStsServer  # noqa: E402


def _make_broker(tmp_path: Path, endpoint: str, api_key: str) -> DelegationBroker:
    key_file = tmp_path / "sts.key"
    key_file.write_text(api_key + "\n", encoding="utf-8")
    os.chmod(key_file, 0o600)
    cfg_path = tmp_path / "delegation.json"
    cfg_path.write_text(
        json.dumps(
            {
                "version": 1,
                "enabled": True,
                "endpoint": endpoint,
                "allow_loopback_http": True,
                "api_key_file": str(key_file),
                "api_key_header": "X-API-Key",
                "token_env": "HELIOS_DELEGATION_TOKEN",
                "default_aud": ["service-a"],
                "default_scope": ["service-a:read"],
                "default_methods": ["GET"],
            }
        ),
        encoding="utf-8",
    )
    os.chmod(cfg_path, 0o600)
    return DelegationBroker(config_path=cfg_path)


def test_per_session_drivers_accept_defensive_delegation_env_copy(tmp_path: Path) -> None:
    drivers = [
        ClaudeCliDriver(cwd=str(tmp_path)),
        CodexCliDriver(cwd=str(tmp_path), model="gpt-5"),
        GeminiCliDriver(cwd=str(tmp_path), model="gemini-pro"),
        MuseServeDriver(cwd=str(tmp_path), model="muse-1"),
        KimiAcpDriver(cwd=str(tmp_path), model="kimi-1"),
        OpenRouterDriver(cwd=str(tmp_path), model="openrouter/test"),
    ]
    sample = {"HELIOS_DELEGATION_TOKEN": "tok-value"}
    for drv in drivers:
        drv.set_delegation_env(sample)
        sample["HELIOS_DELEGATION_TOKEN"] = "mutated"
        assert drv._delegation_env == {"HELIOS_DELEGATION_TOKEN": "tok-value"}
        sample["HELIOS_DELEGATION_TOKEN"] = "tok-value"


def test_main_window_delegation_hooks_skip_shared_codex_app_server(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        broker = _make_broker(tmp_path, sts.url, api_key)
        fake_window = SimpleNamespace(_delegation_broker=broker)

        # Shared CodexAppServerDriver must NOT receive a per-Work delegation token
        codex_app = CodexAppServerDriver(cwd=str(tmp_path), model="gpt-5")
        MainWindow._acquire_driver_delegation(
            fake_window,
            codex_app,
            work_id="wrk_shared",
            provider="openai",
            permission_mode="default",
        )
        assert sts.mint_requests == []

        # Per-session ClaudeCliDriver DOES receive a per-Work delegation token
        claude = ClaudeCliDriver(cwd=str(tmp_path))
        claude._helios_work_id = "wrk_claude"
        MainWindow._acquire_driver_delegation(
            fake_window,
            claude,
            work_id="wrk_claude",
            provider="anthropic",
            permission_mode="default",
        )
        assert len(sts.mint_requests) == 1
        assert "HELIOS_DELEGATION_TOKEN" in claude._delegation_env

        # Closing window revokes tracked lease cleanly
        MainWindow._shutdown_delegation_broker(fake_window)
        assert len(sts.revoke_requests) == 1
    finally:
        sts.close()
