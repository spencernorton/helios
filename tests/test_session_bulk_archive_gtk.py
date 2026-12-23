"""Select mode can archive every selected session, not only delete them."""

from __future__ import annotations

import json
import os
import time

import pytest

gi = pytest.importorskip("gi")
try:
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
except ValueError:  # pragma: no cover - host without the GTK4/Adw typelibs
    pytest.skip("Gtk 4.0 / Adw 1 unavailable", allow_module_level=True)

from gi.repository import Adw, Gtk  # noqa: E402

if not Gtk.init_check():  # pragma: no cover - no display to build widgets on
    pytest.skip("no display for GTK widgets", allow_module_level=True)

from helios.backend import session_archiver  # noqa: E402
from helios.backend.projects import Project, Session  # noqa: E402
from helios.widgets import session_list as SL  # noqa: E402

Adw.init()


@pytest.fixture
def sidebar(tmp_path, monkeypatch):
    """A real SessionList with two local rows and one read-only pool row."""
    monkeypatch.setattr(session_archiver._self, "ARCHIVE_ROOT", tmp_path / "archive")
    monkeypatch.setattr(SL, "discover_active_session_ids", lambda **_kw: set())
    monkeypatch.setattr(SL, "discover_local_sessions", lambda: [])
    widget = SL.SessionList()
    widget.reload = lambda **_kw: None
    sessions = {}
    for sid, read_only in (("one", False), ("two", False), ("pool", True)):
        path = tmp_path / f"{sid}.jsonl"
        path.write_text(json.dumps({"sessionId": sid, "type": "assistant"}) + "\n")
        project = Project(
            dirname="-home-alice-proj",
            cwd="/home/alice/proj",
            path=tmp_path,
            origin="host" if read_only else "local",
            read_only=read_only,
        )
        session = Session(
            project=project, session_id=sid, path=path, mtime=time.time(), size=1
        )
        row = SL._SessionRow(
            session,
            SL.SessionStatus(state=SL.STATE_IDLE, last_response_at=0.0),
            on_delete=lambda _s: None,
        )
        widget._listbox.append(row)
        widget._rows_by_id[sid] = row
        sessions[sid] = session
    widget._scroller.set_child(widget._listbox)
    yield widget, sessions
    widget.shutdown()


def _dialogs(monkeypatch) -> list[Adw.AlertDialog]:
    shown: list[Adw.AlertDialog] = []
    monkeypatch.setattr(Adw.AlertDialog, "present", lambda dlg, _root: shown.append(dlg))
    return shown


def test_select_all_offers_archive_beside_delete(sidebar):
    widget, _sessions = sidebar
    widget._set_select_mode(True)
    assert not widget._archive_btn.get_sensitive()

    widget._select_all_btn.emit("clicked")
    # The read-only pool row is never part of a bulk action.
    assert widget._archive_btn.get_label() == "Archive 2"
    assert widget._delete_btn.get_label() == "Delete 2"
    assert widget._archive_btn.get_sensitive() and widget._delete_btn.get_sensitive()

    widget._listbox.unselect_all()
    assert widget._archive_btn.get_label() == "Archive"
    assert not widget._archive_btn.get_sensitive()


def test_action_bar_fits_the_narrowest_sidebar(sidebar, monkeypatch):
    """DejaVu Sans is wide, and CI has no narrower font: both rows must shrink."""
    widget, _sessions = sidebar
    settings = Gtk.Settings.get_default()
    before = settings.get_property("gtk-font-name")
    settings.set_property("gtk-font-name", "DejaVu Sans 16")
    try:
        monkeypatch.setattr(widget, "_deletable_selected_sessions", lambda: [None] * 1234)
        widget._set_select_mode(True)
        assert widget._archive_btn.get_label() == "Archive 1234"
        bar = widget._action_revealer.get_child()
        minimum = bar.measure(Gtk.Orientation.HORIZONTAL, -1).minimum
    finally:
        settings.set_property("gtk-font-name", before)
    assert minimum <= 280  # MainWindow's set_min_sidebar_width


def test_bulk_archive_asks_then_moves_every_transcript(sidebar, monkeypatch, tmp_path):
    widget, sessions = sidebar
    shown = _dialogs(monkeypatch)
    window = Gtk.Window(child=widget)
    archived: list[list[str]] = []
    widget.connect("sessions-archived", lambda _w, ids: archived.append(sorted(ids)))
    widget.connect("sessions-deleted", lambda *_a: pytest.fail("archive never deletes"))
    widget._set_select_mode(True)
    widget._select_all_btn.emit("clicked")

    widget._archive_btn.emit("clicked")
    assert shown[0].get_heading() == "Archive 2 sessions?"
    assert "stopped" not in shown[0].get_body()
    shown[0].emit("response", "cancel")
    assert archived == [] and sessions["one"].path.exists()

    widget._archive_btn.emit("clicked")
    shown[1].emit("response", "archive")
    assert archived == [["one", "two"]]
    dest = tmp_path / "archive" / "-home-alice-proj"
    assert sorted(p.name for p in dest.iterdir()) == ["one.jsonl", "two.jsonl"]
    assert not sessions["one"].path.exists() and sessions["pool"].path.exists()
    assert not widget._select_mode
    window.set_child(None)
    window.destroy()


def test_archiving_a_working_chat_says_it_will_be_stopped(sidebar, monkeypatch):
    widget, sessions = sidebar
    shown = _dialogs(monkeypatch)
    window = Gtk.Window(child=widget)
    # Both rows still paint as idle: the drivers know before the next poll.
    widget.set_working_ids_provider(lambda: {"one", "elsewhere"})

    widget._show_archive_dialog([sessions["one"], sessions["two"]])
    assert "1 is still working and will be stopped." in shown[0].get_body()
    assert shown[0].get_default_response() == "cancel"
    # The fixture's folder, not a hardcoded ~/.helios: HELIOS_STATE_DIR moves it.
    assert f"kept in {os.path.join('~', 'archive')}." in shown[0].get_body()
    window.set_child(None)
    window.destroy()
