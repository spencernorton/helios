"""Nobody sees a covered window, so a streaming answer need not be laid out 16 times a second."""

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from helios.widgets import transcript_view  # noqa: E402

if not Gtk.init_check():
    pytest.skip("no display available", allow_module_level=True)
Adw.init()


class Answer:
    blocks = ()


def test_a_covered_window_writes_slowly_and_catches_up_at_once(monkeypatch):
    waits, removed, written = [], [], []
    monkeypatch.setattr(transcript_view.GLib, "timeout_add", lambda ms, *_: waits.append(ms) or 7)
    monkeypatch.setattr(transcript_view.GLib, "source_remove", removed.append)
    view = transcript_view.TranscriptView()
    monkeypatch.setattr(view, "_flush_streaming", lambda: written.append(True))

    view.show_streaming_assistant(Answer())
    assert waits.pop() == view._STREAM_RENDER_INTERVAL_MS
    view._streaming_flush_id = 0

    view.set_covered(True)
    view.show_streaming_assistant(Answer())
    assert waits.pop() == view._COVERED_RENDER_INTERVAL_MS
    assert not written

    view.set_covered(False)
    assert removed == [7] and written == [True]
