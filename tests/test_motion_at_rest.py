"""What is not shown must not keep the window drawing."""

import time
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

import helios  # noqa: E402
from helios.widgets.activity_indicator import ActivityIndicator  # noqa: E402

pytestmark = pytest.mark.skipif(not Gtk.init_check(), reason="GTK display unavailable")


def run(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        GLib.MainContext.default().iteration(False) or time.sleep(0.002)


def test_a_hidden_activity_line_stands_still():
    style, display = Gtk.CssProvider(), Gdk.Display.get_default()
    style.load_from_path(str(Path(helios.__file__).parent / "resources/style/helios.css"))
    Gtk.StyleContext.add_provider_for_display(display, style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    line, frames = ActivityIndicator(), []
    window = Gtk.Window(child=line)
    try:
        window.present()
        window.get_frame_clock().connect("update", lambda *_: frames.append(1))

        def drawn() -> int:
            run(0.6)  # the line comes and goes in 220 ms
            before = len(frames)
            run(0.5)
            return len(frames) - before

        assert drawn() < 3  # never shown so far
        line.set_activity("thinking")
        assert drawn() > 5
        line.set_activity("bash", "make")
        run(0.6)
        assert line._pulse_dot.has_css_class("helios-hidden")
        line.set_activity("thinking")
        run(0.6)
        assert not line._pulse_dot.has_css_class("helios-hidden")
        line.clear()
        assert drawn() < 3
    finally:
        line.shutdown()
        window.destroy()
        Gtk.StyleContext.remove_provider_for_display(display, style)
