"""A vertical transcript that only rewraps nearby messages during a resize."""

from __future__ import annotations

from typing import NamedTuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import GLib, Graphene, Gsk, Gtk


class _Allocation(NamedTuple):
    y: int
    width: int
    height: int


class AnchoredScroller(Gtk.Widget):
    """Commit sticky or reader-relative scrolling in the same frame as reflow.

    GtkViewport publishes its new bounds *after* positioning the content at
    the old offset. A correction made during that signal can lose its request
    for another allocation. Apply the new translation before returning to
    the overlay. The second pass reuses the already measured transcript.
    """

    def __init__(self, scroller: Gtk.ScrolledWindow):
        super().__init__(hexpand=True, vexpand=True)
        scroller.set_parent(self)

    def do_dispose(self):
        if (child := self.get_first_child()) is not None:
            child.unparent()
        Gtk.Widget.do_dispose(self)

    def do_get_request_mode(self):
        return self.get_first_child().get_request_mode()

    def do_measure(self, orientation, for_size):
        return self.get_first_child().measure(orientation, for_size)

    def do_size_allocate(self, width, height, baseline):
        scroller = self.get_first_child()
        adjustment = scroller.get_vadjustment()
        before = adjustment.get_value()
        scroller.allocate(width, height, baseline, None)
        viewport = scroller.get_child()
        if viewport is not None and adjustment.get_value() != before:
            viewport.queue_allocate()
            scroller.allocate(width, height, baseline, None)


class TranscriptRows(Gtk.Widget):
    """Keep the live widgets, their selections and their accessibility tree.

    A box would ask every wrapped label in the entire history for a new height
    at every intermediate width. Keep distant rows at their last allocated
    width until the drag pauses. They still measure at that width, so edits,
    tool results and visibility changes continue to affect the scroll range.
    """

    SPACING = 4
    SETTLE_MS = 140

    def __init__(self, adjustment: Gtk.Adjustment):
        super().__init__(css_name="box", accessible_role=Gtk.AccessibleRole.GROUP)
        self._adjustment = adjustment
        self._positions: dict[Gtk.Widget, _Allocation] = {}
        self._last_width = 0
        self._settle_id = 0
        self._anchor = None
        self._stopped = False

    def append(self, child):
        child.set_parent(self)

    def insert_child_after(self, child, previous):
        child.insert_after(self, previous)

    def remove(self, child):
        self._positions.pop(child, None)
        child.unparent()
        if self.get_first_child() is None:
            self._cancel_settle()
            self._last_width = 0
            self._anchor = None

    def shutdown(self):
        self._stopped = True
        self._cancel_settle()

    def do_dispose(self):
        self.shutdown()
        while (child := self.get_first_child()) is not None:
            self.remove(child)
        Gtk.Widget.do_dispose(self)

    def _cancel_settle(self):
        if self._settle_id:
            GLib.source_remove(self._settle_id)
            self._settle_id = 0

    def _settle(self):
        self._settle_id = 0
        self.queue_resize()
        return False

    def finish_resize(self):
        """A scroll into distant history needs up-to-date wrapping immediately."""
        if self._settle_id:
            self._cancel_settle()
            self.queue_resize()

    def take_anchor(self):
        anchor, self._anchor = self._anchor, None
        return anchor

    def _children(self):
        child = self.get_first_child()
        while child is not None:
            if child.should_layout():
                yield child
            child = child.get_next_sibling()

    def _rows(self, width):
        page = self._adjustment.get_page_size()
        top = self._adjustment.get_value() - self.get_margin_top()
        resizing = width > 0 and page > 0 and (width != self._last_width or self._settle_id)
        for child in self._children():
            old = self._positions.get(child)
            # Overscan by a page in either direction. New rows always get the
            # real width, even if appended in the middle of a drag.
            size = width
            if resizing and old and (old.y + old.height < top - page or old.y > top + 2 * page):
                size = old.width
            minimum, natural, _, _ = child.measure(Gtk.Orientation.VERTICAL, size)
            yield child, size, minimum, natural

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        minimum = natural = 0
        if orientation == Gtk.Orientation.HORIZONTAL:
            for child in self._children():
                lo, hi, _, _ = child.measure(orientation, -1)
                minimum, natural = max(minimum, lo), max(natural, hi)
        else:
            for i, (_, _, lo, hi) in enumerate(self._rows(for_size)):
                gap = self.SPACING if i else 0
                minimum += gap + lo
                natural += gap + hi
        return minimum, natural, -1, -1

    def do_size_allocate(self, width, height, baseline):
        positions = {}
        rows = list(self._rows(width))
        natural = sum(hi for _, _, _, hi in rows) + self.SPACING * max(0, len(rows) - 1)
        top = self._adjustment.get_value() - self.get_margin_top()
        self._anchor = None
        deferred = rewrapped = False
        y = 0
        for child, size, lo, hi in rows:
            h = hi if height >= natural else lo
            old = self._positions.get(child)
            if old and old.width != size:
                rewrapped = True
            if rewrapped and old and old.y - self.SPACING <= top < old.y + old.height and old.y != y:
                # GtkViewport updates its adjustment just after allocating us.
                # Keep the same row under the reader when earlier rows reflow.
                offset = min(top - old.y, h)
                self._anchor = self.get_margin_top() + y + offset
            positions[child] = _Allocation(y, size, h)
            child.allocate(size, h, -1, Gsk.Transform.new().translate(Graphene.Point().init(0, y)))
            y += h + self.SPACING
            deferred |= size != width
        self._positions = positions
        if width != self._last_width:
            self._last_width = width
            self._cancel_settle()
            if deferred and not self._stopped:
                self._settle_id = GLib.timeout_add(self.SETTLE_MS, self._settle)
