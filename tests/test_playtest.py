"""Unit tests for trusted playtest slots and helios-playtest rich cards."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helios.backend import playtest, rich_chat, ui_state


@pytest.fixture()
def isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "helios-state"
    state.mkdir()
    monkeypatch.setenv("HELIOS_STATE_DIR", str(state))
    monkeypatch.setattr(ui_state, "_STORE", None, raising=False)
    return state


def _make_launcher(path: Path, mode: int = 0o755) -> Path:
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(mode)
    return path


def _write_slot(state: Path, slot: str, launcher: Path, build_dir: Path) -> Path:
    pdir = state / "playtest"
    pdir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "slot": slot,
        "title": "Demo Game · Preview",
        "project_cwd": str(build_dir.parent),
        "launcher": str(launcher),
        "current": "rev-2",
        "supports_remote": True,
        "revisions": {
            "rev-2": {
                "label": "Build 2 (abc1234)",
                "summary": "Updated water and shoreline shading",
                "built_at": "2026-12-21T03:06:07Z",
                "build_dir": str(build_dir),
                "default_target": "level-alpha",
                "compare_default": "rev-1",
                "targets": [
                    {"id": "level-alpha", "label": "Alpha Valley"},
                    {"id": "level-beta", "label": "Beta Coast"},
                ],
            },
            "rev-1": {
                "label": "Build 1 (baseline)",
                "build_dir": str(build_dir),
                "default_target": "level-alpha",
                "targets": [
                    {"id": "level-alpha", "label": "Alpha Valley"},
                ],
            },
        },
    }
    out = pdir / f"{slot}.json"
    out.write_text(json.dumps(manifest), encoding="utf-8")
    return out


def test_slug_validation():
    assert playtest.is_valid_slug("demo-game")
    assert playtest.is_valid_slug("build_0.22.1")
    for bad in ("", "../etc", "foo/bar", "a b", ";rm -rf", "-leading"):
        assert not playtest.is_valid_slug(bad)


def test_resolve_launch_and_security_guards(isolated_state: Path, tmp_path: Path):
    launcher = _make_launcher(tmp_path / "demo-playtest")
    build_dir = tmp_path / "build"
    build_dir.mkdir()
    _write_slot(isolated_state, "demo-game", launcher, build_dir)

    plan = playtest.resolve_launch("demo-game")
    assert plan.revision_id == "rev-2"
    assert plan.target_id == "level-alpha"
    assert plan.target_label == "Alpha Valley"
    assert plan.argv == (
        str(launcher.resolve()),
        "launch",
        "--slot",
        "demo-game",
        "--revision",
        "rev-2",
        "--target",
        "level-alpha",
    )

    remote_plan = playtest.resolve_launch(
        "demo-game", revision="rev-2", target="level-beta", action="remote"
    )
    assert remote_plan.argv[-1] == "--remote"
    assert remote_plan.target_label == "Beta Coast"

    stop_plan = playtest.resolve_launch("demo-game", action="stop")
    assert stop_plan.argv == (str(launcher.resolve()), "stop", "--slot", "demo-game")

    with pytest.raises(playtest.PlaytestError):
        playtest.resolve_launch("demo-game", target="nonexistent-level")
    with pytest.raises(playtest.PlaytestError):
        playtest.resolve_launch("demo-game", revision="nope")
    with pytest.raises(playtest.PlaytestError):
        playtest.resolve_launch("demo-game", action="shell")

    launcher.chmod(0o777)
    with pytest.raises(playtest.PlaytestError, match="world-writable"):
        playtest.resolve_launch("demo-game")
    launcher.chmod(0o755)

    assert not playtest.is_slot_allowed(plan.trust_key)
    playtest.allow_slot(plan.trust_key)
    assert playtest.is_slot_allowed(plan.trust_key)


def test_active_run_info_matches_pid_and_ticks(isolated_state: Path, tmp_path: Path):
    pid_file = tmp_path / "player.pid"
    pid = os.getpid()
    stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    ticks = int(stat_text.rsplit(")", 1)[1].split()[19])
    pid_file.write_text(json.dumps({"pid": pid, "start_ticks": ticks, "revision": "rev-2"}))

    slot = playtest.PlaytestSlot(
        slot="demo-game", title="Demo", launcher="/bin/true", pid_file=str(pid_file)
    )
    info = playtest.active_run_info(slot)
    assert info is not None
    assert info["revision"] == "rev-2"

    pid_file.write_text(json.dumps({"pid": pid, "start_ticks": ticks + 999, "revision": "rev-2"}))
    assert playtest.active_run_info(slot) is None


def test_rich_chat_parses_helios_playtest_block():
    text = """
slot: demo-game
revision: rev-2
target: level-alpha
compare: rev-1
title: Demo Build Ready
summary: Native preview build with updated lighting.
controls: WASD pan · Wheel zoom · F5 reload · Esc exit
"""
    block = rich_chat.classify_rich_fence("helios-playtest", "", text)
    assert isinstance(block, rich_chat.PlaytestBlock)
    assert block.slot == "demo-game"
    assert block.revision == "rev-2"
    assert block.target == "level-alpha"
    assert block.compare == "rev-1"
    assert block.title == "Demo Build Ready"

    assert rich_chat.classify_rich_fence("helios-playtest", "", "slot: ../bad") is None
