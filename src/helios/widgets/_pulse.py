"""Movement without an end: dots that pulse, and the spinner.

GTK works on an endless CSS animation at the full rate of the display, however few
steps it has. One pulsing dot took 6 % of a core on a Mac, for as long as any chat was
at work. Here one timer moves them all, twelve times a second and in the same frame,
and only while their window may move (see _sync_motion_state() in window_workspace.py).
"""

from __future__ import annotations

import math
import time
import weakref
from collections.abc import Callable
from functools import partial

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Graphene, Gtk  # noqa: E402

STEPS = 12  # a second

_moving: weakref.WeakKeyDictionary[Gtk.Widget, Callable[[Gtk.Widget, float], None]] = weakref.WeakKeyDictionary()
_timer = 0


def pulse(widget: Gtk.Widget, seconds: float, lowest: float) -> None:
    """Fade to ``lowest`` opacity and back, once in so many seconds, until still()."""
    _start(widget, partial(_fade, seconds, lowest))


def still(widget: Gtk.Widget) -> None:
    if _moving.pop(widget, None):
        widget.set_opacity(1)


class Spinner(Gtk.Image):
    """Turns while it is shown. Gtk.Spinner redraws at the full rate of the display."""

    __gtype_name__ = "HeliosSpinner"

    def __init__(self) -> None:
        super().__init__(icon_name="helios-spinner-symbolic", pixel_size=20)
        self._turned = 0

    def do_map(self) -> None:
        Gtk.Image.do_map(self)
        _start(self, Spinner._turn)

    def do_unmap(self) -> None:
        still(self)
        Gtk.Image.do_unmap(self)

    def _turn(self, now: float) -> None:
        self._turned = int(now * STEPS) * 360 // STEPS % 360
        self.queue_draw()

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        x, y = self.get_width() / 2, self.get_height() / 2
        snapshot.translate(Graphene.Point().init(x, y))
        snapshot.rotate(self._turned)
        snapshot.translate(Graphene.Point().init(-x, -y))
        Gtk.Image.do_snapshot(self, snapshot)


def _fade(seconds: float, lowest: float, widget: Gtk.Widget, now: float) -> None:
    widget.set_opacity(1 - (1 - lowest) * (1 - math.cos(math.tau * now / seconds)) / 2)


def _start(widget: Gtk.Widget, move: Callable[[Gtk.Widget, float], None]) -> None:
    global _timer
    if widget not in _moving:  # do not wait for the others, which may be at rest
        if _timer:
            GLib.source_remove(_timer)
        _timer = GLib.timeout_add(1000 // STEPS, _step)
    _moving[widget] = move


def _may_move(widget: Gtk.Widget) -> bool:
    window = widget.get_root()
    if window is None or not widget.get_mapped() or window.has_css_class("reduced-motion"):
        return False
    if isinstance(widget, Spinner):
        # Also in an unfocused window: people keep one in view to see that work goes on.
        return not window.has_css_class("covered")
    return not (window.has_css_class("animations-paused") or window.get_state_flags() & Gtk.StateFlags.BACKDROP)


def _step() -> bool:
    global _timer
    now, moved = time.monotonic(), False
    for widget, move in list(_moving.items()):
        if _may_move(widget):
            move(widget, now)
            moved = True
        else:
            widget.set_opacity(1)
    # While nothing may move, once a second is enough to notice that something may again.
    _timer = GLib.timeout_add(1000 // STEPS if moved else 1000, _step) if _moving else 0
    return False
