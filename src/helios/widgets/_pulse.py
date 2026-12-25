"""Movement without an end: dots that pulse, and the spinner.

GTK works on an endless CSS animation at the full rate of the display, however few
steps it has. One dot took 6 % of a core on a Mac, for as long as any chat was at work.
Here one timer moves them all in the same frame, and only while their window may move
(see _sync_motion_state() in window_workspace.py).
"""

from __future__ import annotations

import weakref
from collections.abc import Callable
from functools import partial

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Graphene, Gtk  # noqa: E402

STEPS = 12  # a second
# How far a pulse has faded, step by step. A new picture costs 2 ms on a Mac, whatever
# moves in it, so all pulses share this beat: six pictures in two seconds.
BEAT = (0,) * 15 + (0.35, 0.75) + (1,) * 5 + (0.75, 0.35)

_moving: weakref.WeakKeyDictionary[Gtk.Widget, Callable[[Gtk.Widget, int], None]] = weakref.WeakKeyDictionary()
_timer = _step = 0


def pulse(widget: Gtk.Widget, lowest: float, late: int = 0) -> None:
    """Fade to ``lowest`` opacity and back with every beat, so many steps late, until still()."""
    _start(widget, partial(_fade, lowest, late))


def still(widget: Gtk.Widget) -> None:
    if _moving.pop(widget, None):
        widget.set_opacity(1)


class Spinner(Gtk.Image):
    """Turns while it is shown. Gtk.Spinner redraws at the full rate of the display."""

    def __init__(self) -> None:
        super().__init__(icon_name="helios-spinner-symbolic", pixel_size=20)
        self._turned = 0

    def do_map(self) -> None:
        Gtk.Image.do_map(self)
        _start(self, Spinner._turn)

    def do_unmap(self) -> None:
        still(self)
        Gtk.Image.do_unmap(self)

    def _turn(self, step: int) -> None:
        self._turned = step % STEPS * 360 / STEPS
        self.queue_draw()

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        x, y = self.get_width() / 2, self.get_height() / 2
        snapshot.translate(Graphene.Point().init(x, y))
        snapshot.rotate(self._turned)
        snapshot.translate(Graphene.Point().init(-x, -y))
        Gtk.Image.do_snapshot(self, snapshot)


def _fade(lowest: float, late: int, widget: Gtk.Widget, step: int) -> None:
    widget.set_opacity(1 - (1 - lowest) * BEAT[(step - late) % len(BEAT)])


def _start(widget: Gtk.Widget, move: Callable[[Gtk.Widget, int], None]) -> None:
    global _timer
    if widget not in _moving:  # do not wait for the others, which may be at rest
        if _timer:
            GLib.source_remove(_timer)
        _timer = GLib.timeout_add(1000 // STEPS, _tick)
    _moving[widget] = move


def _may_move(widget: Gtk.Widget) -> bool:
    window = widget.get_root()
    if window is None or not widget.get_mapped() or window.has_css_class("reduced-motion"):
        return False
    if isinstance(widget, Spinner):
        # Also in an unfocused window: people keep one in view to see that work goes on.
        return not window.has_css_class("covered")
    return not (window.has_css_class("animations-paused") or window.get_state_flags() & Gtk.StateFlags.BACKDROP)


def _tick() -> bool:
    global _timer, _step
    _step, moved = _step + 1, False
    for widget, move in list(_moving.items()):
        if _may_move(widget):
            move(widget, _step)
            moved = True
        else:
            widget.set_opacity(1)
    # While nothing may move, once a second is enough to notice that something may again.
    _timer = GLib.timeout_add(1000 // STEPS if moved else 1000, _tick) if _moving else 0
    return False
