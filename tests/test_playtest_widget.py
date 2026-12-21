"""Headless GTK4 widget tests for PlaytestCard rendering and launch actions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from helios.backend import rich_chat  # noqa: E402
from helios.widgets.markdown import render_markdown  # noqa: E402
from helios.widgets.rich_cards import PlaytestCard  # noqa: E402


def _walk_widgets(root: Gtk.Widget):
    yield root
    child = root.get_first_child()
    while child is not None:
        yield from _walk_widgets(child)
        child = child.get_next_sibling()


def _gtk_ready() -> bool:
    try:
        return bool(Gtk.init_check())
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _gtk_ready(), reason="GTK display unavailable")


def test_playtest_card_staged_and_action_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    state = tmp_path / "helios-state"
    (state / "playtest").mkdir(parents=True)
    monkeypatch.setenv("HELIOS_STATE_DIR", str(state))

    launcher = tmp_path / "demo-playtest"
    launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    launcher.chmod(0o755)
    build_dir = tmp_path / "build"
    build_dir.mkdir()

    manifest = {
        "schema_version": 1,
        "slot": "demo-game",
        "title": "Demo Game",
        "launcher": str(launcher),
        "current": "rev-2",
        "supports_remote": True,
        "revisions": {
            "rev-2": {
                "label": "Build 2",
                "summary": "Updated shading pass",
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
                    {"id": "level-beta", "label": "Beta Coast"},
                ],
            },
        },
    }
    (state / "playtest" / "demo-game.json").write_text(json.dumps(manifest), encoding="utf-8")

    md = """```helios-playtest
slot: demo-game
revision: rev-2
target: level-beta
compare: rev-1
summary: Ready to playtest
```"""
    tree = render_markdown(md, cwd=str(tmp_path))
    cards = [w for w in _walk_widgets(tree) if isinstance(w, PlaytestCard)]
    assert len(cards) == 1
    card = cards[0]
    assert card._selected_target == "level-beta"

    win = Gtk.Window()
    group = Gio.SimpleActionGroup()
    launched: list[dict] = []
    act = Gio.SimpleAction.new("launch-playtest", GLib.VariantType.new("s"))
    act.connect("activate", lambda _a, p: launched.append(json.loads(p.get_string())))
    group.add_action(act)
    win.insert_action_group("win", group)
    win.set_child(tree)

    play_buttons = [
        w for w in _walk_widgets(card)
        if isinstance(w, Gtk.Button) and w.has_css_class("suggested-action")
    ]
    assert len(play_buttons) == 1
    play_buttons[0].emit("clicked")
    assert len(launched) == 1
    assert launched[0] == {
        "slot": "demo-game",
        "revision": "rev-2",
        "target": "level-beta",
        "action": "launch",
    }
    win.destroy()


def test_playtest_card_unstaged_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HELIOS_STATE_DIR", str(tmp_path / "empty-state"))
    block = rich_chat.PlaytestBlock(slot="missing-slot", revision="rev-1", title="Missing")
    card = PlaytestCard(block)
    labels = [w.get_label() for w in _walk_widgets(card) if isinstance(w, Gtk.Label)]
    assert any("Not staged" in lbl for lbl in labels)
    suggested = [
        w for w in _walk_widgets(card)
        if isinstance(w, Gtk.Button) and w.has_css_class("suggested-action")
    ]
    assert not suggested
