"""Exercise the real periodic sidebar and composer against a separate backend."""

import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from activity_fixture import backend, eventually, histories  # noqa: E402
from helios.backend.work_coordinator import WorkCoordinator  # noqa: E402
from helios.widgets.composer import Composer  # noqa: E402
from helios.widgets.session_list import SessionList  # noqa: E402
from helios.window_recovery import WindowRecoveryMixin  # noqa: E402

pytestmark = pytest.mark.skipif(not Gtk.init_check(), reason="GTK display unavailable")


class Observer(WindowRecoveryMixin):
    _destroyed = False

    def __init__(self, coordinator):
        self._work_coordinator = coordinator
        self._composer = Composer()
        self._stuck_attempt_banner = Adw.Banner.new("")
        self._driver_manager = None

    def _current_work_id(self):
        return self.work_id


def test_external_turn_repaints_without_reload_or_selection_change(tmp_path, monkeypatch):
    Adw.init()
    monkeypatch.setattr(SessionList, "_STATUS_REFRESH_MS", 150)
    ids = {"anthropic": "fixture-a", "openai": "fixture-b"}
    sessions = histories(tmp_path, ids)
    coord = WorkCoordinator()
    observer = Observer(coord)
    observer.work_id = coord.resolve_native_work("anthropic", ids["anthropic"]).work_id
    sidebar = SessionList(work_store=coord.store)
    sidebar.connect("execution-views", observer._on_execution_views)
    sidebar._local_sessions = sessions
    sidebar._render(preserve_selection=False)
    # Pending worker results must not pin an old mtime as an answer time.
    sessions[1].mtime = sessions[0].mtime - 100
    sidebar._render(preserve_selection=True)
    assert sidebar._listbox.get_row_at_index(0).session is sessions[0]
    first, second = (sidebar._rows_by_id[s.session_id] for s in sessions)
    sidebar.set_working_ids_provider(lambda: set())
    composer = observer._composer
    sent = []
    composer.connect("send", lambda _, text: sent.append(text))
    composer.set_text("A pending draft")

    def step():
        GLib.MainContext.default().iteration(False)
        time.sleep(0.005)

    def has(row, state):
        return row._dot.has_css_class("helios-status-" + state)

    try:
        eventually(lambda: has(first, "idle") and has(second, "awaiting"), step)
        with backend(ids) as send:
            observer._sync_stuck_attempt_banner()
            assert not observer._stuck_attempt_banner.get_revealed()
            composer._submit()
            assert not sent and composer.current_text() == "A pending draft"
            eventually(lambda: has(first, "working") and has(second, "working"), step)
            assert "another Helios" in composer._external_banner.get_title()
            send("anthropic", "quiet")
            eventually(lambda: has(first, "waiting"), step)
            send("anthropic", "question")
            eventually(lambda: has(first, "question"), step)
            assert "Answer required" in composer._external_banner.get_title()
            send("anthropic", "progress")
            eventually(
                lambda: has(first, "working") and "progress" in first._activity.get_text(), step
            )
            assert not has(first, "question") and not has(first, "waiting")
            send("openai", "failed")
            send("anthropic", "completed")
            eventually(lambda: has(first, "idle") and has(second, "errored"), step)
            assert not composer._external_banner.get_revealed()
            assert composer._send_btn.get_sensitive() and not sent
            assert not first._activity.get_text()
    finally:
        sidebar.shutdown()
        composer.shutdown()
        coord.store.close()
