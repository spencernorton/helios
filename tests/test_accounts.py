"""One Accounts view: identity per provider and the CLI flow that changes it."""
from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

from helios.backend import accounts, google_env, model_catalog
from helios.desktop import command_line, in_turn


def _write_agy_token(home: Path, email: str) -> None:
    payload = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode().rstrip("=")
    path = home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"token": {"access_token": "x"}, "id_token": f"h.{payload}.s"}))


def test_gemini_identity_comes_from_agys_token_without_running_agy(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert accounts.read(model_catalog.PROVIDER_GOOGLE).signed_in is False
    _write_agy_token(tmp_path, "person@example.com")
    account = accounts.read(model_catalog.PROVIDER_GOOGLE)
    assert account.signed_in and account.identity == "person@example.com"
    assert google_env.signed_in_email() == "person@example.com"


def test_switch_signs_out_then_in_with_each_providers_own_cli(monkeypatch):
    from helios.backend import codex_env, muse_binary

    monkeypatch.setattr(codex_env, "find_codex_binary", lambda: SimpleNamespace(path="/x/codex"))
    monkeypatch.setattr(muse_binary, "find_muse_binary", lambda: SimpleNamespace(path="/x/muse"))
    openai = accounts.terminal_command(model_catalog.PROVIDER_OPENAI, "switch")
    assert openai.startswith(in_turn(command_line("/x/codex", "logout"), command_line("/x/codex", "login"), ""))
    muse = accounts.terminal_command(model_catalog.PROVIDER_MUSE, "sign-in")
    assert muse.startswith(in_turn(command_line("/x/muse", "login"), ""))


def test_openrouter_is_a_key_not_a_terminal_sign_in():
    assert model_catalog.PROVIDER_OPENROUTER not in accounts.TERMINAL_PROVIDERS
    ok, message = accounts.launch(model_catalog.PROVIDER_OPENROUTER, "switch")
    assert not ok and "no terminal sign-in" in message


def test_a_failing_provider_reads_as_an_error_not_a_crash(monkeypatch):
    monkeypatch.setitem(accounts._READERS, model_catalog.PROVIDER_MUSE, lambda: 1 / 0)
    account = accounts.read(model_catalog.PROVIDER_MUSE)
    assert not account.signed_in and "division" in account.error


def test_keyring_sign_in_reads_the_account_from_agys_log(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    log = tmp_path / ".gemini" / "antigravity-cli" / "log"
    log.mkdir(parents=True)
    (log / "cli-1.log").write_text("I1022 server_oauth.go:224] applyAuthResult: email=old@example.com, authMethod=consumer\n")
    (log / "cli-2.log").write_text("I1022 server_oauth.go:224] applyAuthResult: email=new@example.com, authMethod=consumer\n")
    os.utime(log / "cli-1.log", (1, 1))
    assert google_env.signed_in_email() == "new@example.com"
    assert accounts.read(model_catalog.PROVIDER_GOOGLE).identity == "new@example.com"


def test_terminal_signals_completion_before_waiting_for_enter(tmp_path, monkeypatch):
    marker = tmp_path / "flow's marker"
    monkeypatch.setattr(accounts, "_account_command", lambda *_: "false")
    command = accounts.terminal_command(model_catalog.PROVIDER_ANTHROPIC, "sign-in", marker)
    with subprocess.Popen(
        ["bash", "-c", command], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as terminal:
        try:
            # The pause prints a newline only after the completion file exists.
            assert terminal.stdout is not None
            assert terminal.stdout.readline() == b"\n"
            assert marker.is_file()
            assert terminal.poll() is None
        finally:
            terminal.communicate(b"\n", timeout=3)
