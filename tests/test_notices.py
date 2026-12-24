"""Native layout and lifecycle checks for in-window feedback."""

import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from helios.widgets.notices import TurnError, WindowNotice  # noqa: E402


def _until(predicate):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + 2
    while not predicate() and time.monotonic() < deadline:
        if not context.iteration(False):
            time.sleep(0.01)
    assert predicate()


def test_replacement_cancels_old_timeout_and_leaves_focus_in_composer():
    if not Gtk.init_check():
        pytest.skip("GTK display unavailable")
    window = Gtk.Window(default_width=420, default_height=240)
    overlay = Gtk.Overlay()
    composer = Gtk.Entry(valign=Gtk.Align.END)
    overlay.set_child(composer)
    notice = WindowNotice()
    overlay.add_overlay(notice)
    window.set_child(overlay)
    window.present()
    try:
        composer.grab_focus()
        focus = window.get_focus()
        assert focus is not None
        assert not notice.get_child_visible()

        notice.show_message("Changes saved", timeout=4, kind="success")
        first_timeout = notice._timeout_id
        notice.show_message("Check the account in Settings", timeout=0, kind="warning")
        assert GLib.MainContext.default().find_source_by_id(first_timeout) is None
        assert notice._text.get_text() == "Check the account in Settings"
        assert notice.get_child().has_css_class("helios-notice-warning")
        assert not notice.get_child().has_css_class("helios-notice-success")
        assert window.get_focus() is focus
        _until(notice.get_child_revealed)

        notice.get_child().get_last_child().emit("clicked")
        _until(lambda: not notice.get_child_visible())
        assert window.get_focus() is focus

        notice.show_message("Changes saved", timeout=1, kind="success")
        _until(lambda: not notice.get_reveal_child())
        assert notice._timeout_id == 0
    finally:
        notice.dismiss()
        window.destroy()


def test_an_action_belongs_to_its_own_message_only():
    if not Gtk.init_check():
        pytest.skip("GTK display unavailable")
    notice, done = WindowNotice(), []
    notice.show_message("Helios 1.0.0 is out.", timeout=0, kind="info", action=("Download page", lambda: done.append(1)))
    assert notice._button.get_visible() and notice._button.get_label() == "Download page"
    notice._button.emit("clicked")
    assert done == [1] and not notice.get_reveal_child()

    notice.show_message("Changes saved", timeout=0, kind="success")
    assert not notice._button.get_visible()
    notice._button.emit("clicked")
    assert done == [1]


def test_provider_failure_preserves_literal_copyable_details():
    if not Gtk.init_check():
        pytest.skip("GTK display unavailable")
    message = "Request failed <invalid>\nRetry from Settings.\n" + "details " * 100
    failure = TurnError(message)
    detail = failure.get_first_child().get_next_sibling().get_last_child()
    assert detail.get_text() == message
    assert detail.get_selectable()
    assert failure.get_last_child().get_tooltip_text() == "Copy error"
