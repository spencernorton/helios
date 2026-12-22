"""Read-only text inside a message, an opened row or an approval."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402


def after_frames(widget: Gtk.Widget, count: int, callback: Callable[[], None]) -> None:
    """Call ``callback`` once, ``count`` frames from now."""
    left = iter(range(count - 1, -1, -1))

    def tick(_widget: Gtk.Widget, _clock) -> bool:
        if next(left):
            return True
        callback()
        return False

    widget.add_tick_callback(tick)


def settle_height(view: Gtk.TextView) -> None:
    """Ask for one more layout once the view has had its first.

    GTK measures a text view before any line is laid out. Short text settles
    inside the first allocation, where the resize it then requests is lost, so
    its last line stayed cut off. Connect this to ``map``.
    """
    after_frames(view, 2, view.queue_resize)


def reading_view(text: str, *, monospace: bool = True) -> Gtk.TextView:
    """Selectable, wrapped text that shows every line."""
    view = Gtk.TextView(
        editable=False, cursor_visible=False, monospace=monospace,
        wrap_mode=Gtk.WrapMode.WORD_CHAR,
        left_margin=8, right_margin=8, top_margin=6, bottom_margin=6,
    )
    view.get_buffer().set_text(text)
    view.connect("map", settle_height)
    return view
