"""Regression tests for idle/backdrop/lock animation pausing and SQLite reuse."""

from __future__ import annotations

import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from helios.backend.execution_activity import ViewsReader, read_views
from helios.backend.work_store import WorkStore

_ROOT = Path(__file__).resolve().parent.parent
_CSS = _ROOT / "src" / "helios" / "resources" / "style" / "helios.css"


def _css_body() -> str:
    return re.sub(r"/\*.*?\*/", "", _CSS.read_text(encoding="utf-8"), flags=re.S)


def test_backdrop_and_animations_paused_blanket_precede_restores() -> None:
    body = _css_body()
    blanket = re.search(
        r"\.helios-window:backdrop\s*\*,\s*\.helios-window\.animations-paused\s*\*\s*"
        r"\{[^{}]*animation\s*:\s*none",
        body,
    )
    assert blanket is not None
    for marker in (":backdrop", ".animations-paused"):
        restores = [
            m.start()
            for m in re.finditer(
                rf"(\.helios-window{re.escape(marker)}\s+[^{{}}]*)(?:,|\{{)",
                body,
            )
            if m.start() != blanket.start()
        ]
        assert restores, f"expected restore rules for {marker}"
        assert blanket.start() < min(restores)


def test_question_dot_keeps_shape_ring_when_backdrop_or_paused() -> None:
    body = _css_body()
    rules = [
        (" ".join(m.group(1).split()), m.group(2))
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", body)
    ]
    for marker in (".helios-window:backdrop", ".helios-window.animations-paused"):
        matches = [
            decls
            for sel, decls in rules
            if marker in sel and ".helios-status-dot.helios-status-question" in sel
        ]
        assert len(matches) == 1, f"expected one question restore rule for {marker}"
        assert "animation: none" in matches[0]
        assert "inset" in matches[0]


def test_views_reader_reuses_connection_ends_tx_and_reopens_on_replace(tmp_path) -> None:
    db_path = tmp_path / "work.db"
    ws = WorkStore(db_path)
    ws.create_work(objective="obj", definition_of_done="dod")
    reader = ViewsReader()
    try:
        assert read_views(db_path, ("missing",), reader=reader) == {}
        conn1 = reader._conn
        assert conn1 is not None
        assert not conn1.in_transaction
        with pytest.raises(sqlite3.OperationalError):
            conn1.execute("CREATE TABLE should_fail (x INT)")

        assert read_views(db_path, ("missing",), reader=reader) == {}
        assert reader._conn is conn1
        assert not conn1.in_transaction

        ws.close()
        new_path = tmp_path / "work-new.db"
        ws2 = WorkStore(new_path)
        ws2.create_work(objective="obj2", definition_of_done="dod2")
        ws2.close()
        os.replace(new_path, db_path)

        assert read_views(db_path, ("missing",), reader=reader) == {}
        assert reader._conn is not None
        assert reader._conn is not conn1

        reader.close()
        assert reader._conn is None
        assert read_views(db_path, ("missing",), reader=reader) == {}
        assert reader._conn is None
    finally:
        reader.close()
        ws.close()


def test_window_active_changed_syncs_motion_even_when_unfocused() -> None:
    pytest.importorskip("gi")
    from helios.window_workspace import WindowWorkspaceMixin

    calls: list[str] = []

    class Dummy(WindowWorkspaceMixin):
        _destroyed = False
        _driver = None
        _next_chat = None

        def is_active(self) -> bool:
            return False

        def _sync_motion_state(self) -> None:
            calls.append("sync")

        def _clear_session_notifications(self, _sid: str) -> None:
            calls.append("clear")

    Dummy()._on_window_active_changed()
    assert calls == ["sync"]


def test_desktop_idle_monitor_tracks_lock_power_owner_and_close() -> None:
    gi = pytest.importorskip("gi")
    gi.require_version("Gio", "2.0")
    from gi.repository import GLib  # noqa: E402

    from helios.desktop_idle import DesktopIdleMonitor

    events: list[tuple[bool, int]] = []
    mon = DesktopIdleMonitor(lambda: events.append((mon.locked, mon.power_save_mode)))

    mon._on_screensaver_signal(None, None, "ActiveChanged", GLib.Variant("(b)", (True,)))
    assert mon.locked is True
    assert mon.idle_blanked is True
    # Duplicate value should not fire again.
    mon._on_screensaver_signal(None, None, "ActiveChanged", GLib.Variant("(b)", (True,)))
    assert events == [(True, 0)]

    mon._on_display_props_changed(
        None,
        GLib.Variant("a{sv}", {"PowerSaveMode": GLib.Variant("i", 3)}),
        [],
    )
    assert mon.power_save_mode == 3
    assert mon.idle_blanked is True

    # Unlocking while displays stay blanked must keep idle_blanked True.
    mon._on_screensaver_signal(None, None, "ActiveChanged", GLib.Variant("(b)", (False,)))
    assert mon.locked is False
    assert mon.idle_blanked is True

    # Waking displays clears idle_blanked.
    mon._on_display_props_changed(
        None,
        GLib.Variant("a{sv}", {"PowerSaveMode": GLib.Variant("i", 0)}),
        [],
    )
    assert mon.power_save_mode == 0
    assert mon.idle_blanked is False

    # Missing name owner resets stuck state cleanly.
    class FakeProxy:
        def __init__(self, owner):
            self._owner = owner

        def get_name_owner(self):
            return self._owner

    mon._set_locked(True)
    mon._set_power_save_mode(3)
    mon._on_screensaver_owner(FakeProxy(None), None)
    mon._on_display_owner(FakeProxy(None), None)
    assert mon.locked is False
    assert mon.power_save_mode == 0

    mon.close()
    mon.close()  # idempotent
    before = len(events)
    mon._on_screensaver_signal(None, None, "ActiveChanged", GLib.Variant("(b)", (True,)))
    mon._on_display_props_changed(
        None,
        GLib.Variant("a{sv}", {"PowerSaveMode": GLib.Variant("i", 3)}),
        [],
    )
    assert mon.locked is False
    assert mon.power_save_mode == 0
    assert len(events) == before


def test_session_list_refresh_mode_pauses_backs_off_and_flushes(monkeypatch) -> None:
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk  # noqa: E402

    if not Gtk.init_check():
        pytest.skip("GTK display unavailable")
    Adw.init()

    from helios.widgets import session_list as SL

    timeouts: list[int] = []
    removed: list[int] = []
    idles: list[object] = []
    next_id = [100]

    def fake_timeout(interval, cb):
        next_id[0] += 1
        timeouts.append(interval)
        return next_id[0]

    monkeypatch.setattr(SL.GLib, "timeout_add", fake_timeout)
    monkeypatch.setattr(SL.GLib, "source_remove", lambda tid: removed.append(tid))
    monkeypatch.setattr(SL.GLib, "idle_add", lambda cb, *args: idles.append((cb, args)) or 1)

    sl = SL.SessionList()
    try:
        assert sl._status_timer_id != 0
        sl.set_refresh_mode("backoff")
        assert timeouts[-1] == SL.SessionList._STATUS_BACKOFF_MS
        assert sl._status_timer_id != 0

        sl.set_refresh_mode("paused")
        assert sl._status_timer_id == 0
        assert sl._tick_status() is False
        assert sl._kick_status_tick() is False

        sl.set_refresh_mode("active")
        assert timeouts[-1] == SL.SessionList._STATUS_REFRESH_MS
        assert sl._status_timer_id != 0
        assert any(cb == sl._kick_status_tick for cb, _ in idles)
    finally:
        sl.shutdown()
        assert sl._views_reader._closed is True


def test_paused_animations_halt_frame_clock_paints_and_resume() -> None:
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

    if not Gtk.init_check():
        pytest.skip("GTK display unavailable")
    Adw.init()

    provider = Gtk.CssProvider()
    provider.load_from_string(_CSS.read_text(encoding="utf-8"))
    display = Gdk.Display.get_default()
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

    win = Gtk.Window()
    win.set_default_size(320, 480)
    win.add_css_class("helios-window")
    win.add_css_class("animations-paused")
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    for idx in range(24):
        dot = Gtk.Box()
        dot.set_size_request(8, 8)
        dot.add_css_class("helios-status-dot")
        if idx % 3 == 0:
            dot.add_css_class("helios-status-errored")
        elif idx % 3 == 1:
            dot.add_css_class("helios-status-awaiting")
        else:
            dot.add_css_class("helios-status-question")
        box.append(dot)
    win.set_child(box)
    ctx = GLib.MainContext.default()
    paints = [0]
    still = 1 if sys.platform == "darwin" else 0  # GDK draws one last frame there

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            ctx.iteration(False)
            time.sleep(0.005)

    try:
        win.present()
        # Let initial configure/map/GL setup paints settle before asserting steady state.
        pump(0.8)
        clock = win.get_frame_clock()
        assert clock is not None
        hid = clock.connect("after-paint", lambda *_: paints.__setitem__(0, paints[0] + 1))
        pump(0.2)

        # Paused (.animations-paused): steady state must produce zero animation paints.
        paints[0] = 0
        pump(0.5)
        assert paints[0] <= still, f"expected 0 paints while paused, got {paints[0]}"

        # Resume on unlock/focus: animations must tick again.
        win.remove_css_class("animations-paused")
        paints[0] = 0
        pump(0.5)
        assert paints[0] > 1, "expected animation paints after resuming"

        # Unfocused (:backdrop): steady state must halt animation paints.
        win.set_state_flags(Gtk.StateFlags.BACKDROP, False)
        pump(0.3)
        paints[0] = 0
        pump(0.5)
        assert paints[0] <= still, f"expected 0 paints in :backdrop, got {paints[0]}"

        # Focus regained: animations resume.
        win.unset_state_flags(Gtk.StateFlags.BACKDROP)
        paints[0] = 0
        pump(0.5)
        assert paints[0] > 1, "expected animation paints after clearing :backdrop"

        # Pause again (lock / PowerSaveMode != 0 / unmap): paints stop cleanly.
        win.add_css_class("animations-paused")
        pump(0.3)
        paints[0] = 0
        pump(0.5)
        assert paints[0] <= still, f"expected 0 paints after re-pausing, got {paints[0]}"
        clock.disconnect(hid)
    finally:
        win.close()
        Gtk.StyleContext.remove_provider_for_display(display, provider)
