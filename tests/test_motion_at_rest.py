"""What is not shown must not keep the window drawing, and the rest only slowly."""

import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from helios.widgets import _pulse  # noqa: E402
from helios.widgets.activity_indicator import ActivityIndicator  # noqa: E402

pytestmark = pytest.mark.skipif(not Gtk.init_check(), reason="GTK display unavailable")


def run(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        GLib.MainContext.default().iteration(False) or time.sleep(0.002)


def test_the_activity_line_moves_slowly_and_only_while_it_is_shown():
    line, frames = ActivityIndicator(), []
    window = Gtk.Window(child=line)
    try:
        window.present()
        window.get_frame_clock().connect("after-paint", lambda *_: frames.append(1))

        def drawn() -> int:
            run(1.4)  # the line comes and goes in 220 ms, and the timer looks once a second
            before = len(frames)
            run(1)
            return len(frames) - before

        assert drawn() < 3  # never shown so far
        line.set_activity("thinking")
        assert 3 < drawn() <= _pulse.STEPS + 3  # and the seconds count on
        line.set_activity("bash", "make")
        assert drawn() < 4  # a tool has a still icon
        line.clear()
        assert drawn() < 3 and line._pulse_dot.get_opacity() == line._title.get_opacity() == 1
    finally:
        line.shutdown()
        window.destroy()


def test_the_spinner_goes_on_in_an_unfocused_window_until_nobody_sees_it():
    spinner, dot = _pulse.Spinner(), Gtk.Label(label="·")
    box = Gtk.Box()
    box.append(spinner)
    box.append(dot)
    window = Gtk.Window(child=box)
    turned = set()
    try:
        _pulse.pulse(dot, 1, 0.45)
        window.present()
        run(0.3)
        window.set_state_flags(Gtk.StateFlags.BACKDROP, False)
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            run(0.05)
            turned.add(spinner._turned)
        assert len(turned) > 5 and dot.get_opacity() == 1
        for hide in ("covered", "reduced-motion"):
            window.add_css_class(hide)
            run(0.2)
            before = spinner._turned
            run(0.4)
            assert spinner._turned == before
            window.remove_css_class(hide)
            run(1.2)
        spinner.set_visible(False)
        assert spinner not in _pulse._moving
    finally:
        _pulse.still(dot)
        window.destroy()
