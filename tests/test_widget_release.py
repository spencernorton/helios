"""Closed sessions must release their widgets.

PyGObject keeps a widget alive while a signal handler on one of its children
captures it, and Python's garbage collector cannot see that cycle.
"""

import gc
import weakref

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

pytestmark = pytest.mark.skipif(not Gtk.init_check(), reason="GTK display unavailable")


def _tool_result(text):
    from helios.backend.transcript import ToolResult
    from helios.widgets.message_bubble import _tool_result_widget

    return _tool_result_widget(ToolResult(tool_use_id="t", content=text, is_error=False), "Bash")


def test_truncated_tool_output_is_released():
    expander = _tool_result("x" * 120_000)
    view = weakref.ref(expander.get_child().get_first_child())
    expander.set_child(None)
    gc.collect()
    assert view() is None


def test_show_full_output_replaces_the_text_and_removes_the_button():
    text = "x" * 120_000
    box = _tool_result(text).get_child()
    view, button = box.get_first_child(), box.get_last_child()
    button.emit("clicked")
    buffer = view.get_buffer()
    assert buffer.get_text(*buffer.get_bounds(), False) == text
    assert box.get_last_child() is view


def test_rebuilt_toolbar_popovers_are_released():
    from helios.widgets.chat_toolbar import ChatToolbar

    bar = ChatToolbar()
    old = [weakref.ref(button.get_popover()) for button in (bar._execution_btn, bar._model_btn)]
    bar._build_effort_popover()
    bar._build_model_popover()
    gc.collect()
    assert [ref() for ref in old] == [None, None]


def test_finished_load_drops_its_turns():
    from helios.backend.transcript import Turn
    from helios.widgets.transcript_view import TranscriptView

    transcript = TranscriptView()
    transcript._bulk_loading = True
    transcript._bulk_render_items = [Turn(role="user")]
    transcript._finish_bulk_load()
    assert transcript._bulk_render_items == []
    transcript.shutdown()
