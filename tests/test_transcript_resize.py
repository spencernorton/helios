"""Exercise actual viewport allocation without depending on a particular GPU or font."""

import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from helios.widgets.markdown import render_markdown
from helios.widgets.transcript_view import TranscriptView

pytestmark = pytest.mark.skipif(not Gtk.init_check(), reason="GTK display unavailable")


class WrappingRow(Gtk.Widget):
    """A deterministic height-for-width child, recording actual layout requests."""

    def __init__(self):
        super().__init__()
        self.widths = set()

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, width):
        size = 60
        if orientation == Gtk.Orientation.VERTICAL:
            self.widths.add(width)
            size = 80 if width > 530 else 130
        return size, size, -1, -1


@pytest.fixture
def transcript():
    Adw.init()
    view = TranscriptView()
    view.show_live_session("/fictional", "")
    rows = [WrappingRow() for _ in range(48)]
    for row in rows:
        view._list.append(row)
    view.allocate(850, 460, -1, None)
    try:
        yield view, rows, view._scroller.get_vadjustment()
    finally:
        view.shutdown()


def assert_viewport_position(view, adj):
    # A correct scrollbar can still accompany a frame at the old translation.
    ok, bounds = view._list.compute_bounds(view._scroller)
    assert ok
    assert bounds.get_y() == pytest.approx(view._list.get_margin_top() - adj.get_value(), abs=1)


def test_drag_rewraps_nearby_rows_and_follows_before_first_paint(transcript):
    view, rows, adj = transcript
    original = rows[0].get_width()
    rows[0].widths.clear()
    for width in (510, 490, 470):
        view.allocate(width, 425, -1, None)
        assert rows[-1].get_width() == view._list.get_width() < original
        assert rows[-1].get_height() == 130
        assert rows[0].get_width() == original
        assert adj.get_value() == adj.get_upper() - adj.get_page_size()
        assert_viewport_position(view, adj)
    assert not {w for w in rows[0].widths if 0 < w < original}

    # Real settle timer. The viewport is unmapped so drive the queued layout.
    deadline = time.monotonic() + 2
    while view._list._settle_id and time.monotonic() < deadline:
        GLib.MainContext.default().iteration(False)
        time.sleep(0.005)
    view.allocate(470, 425, -1, None)
    assert all(r.get_width() == view._list.get_width() for r in rows)
    assert adj.get_value() == adj.get_upper() - adj.get_page_size()
    assert_viewport_position(view, adj)


def test_reader_keeps_the_same_turn_and_offset_when_earlier_rows_rewrap(transcript):
    view, rows, adj = transcript
    row = rows[20]
    top = view._list.get_margin_top()
    adj.set_value(top + 20 * (80 + 4) + 11)
    assert not view._pinned_to_bottom
    view.allocate(470, 460, -1, None)
    assert_viewport_position(view, adj)
    assert row.get_height() == 130
    assert adj.get_value() == top + sum(r.get_height() + 4 for r in rows[:20]) + 11
    view._list.finish_resize()
    view.allocate(470, 460, -1, None)
    assert_viewport_position(view, adj)
    assert adj.get_value() == top + 20 * (130 + 4) + 11
    assert not view._pinned_to_bottom


def test_scroll_during_drag_refreshes_old_widths_and_new_rows_keep_their_order(transcript):
    view, rows, adj = transcript
    view.allocate(470, 460, -1, None)
    view._list.remove(rows[3])
    replacement = WrappingRow()
    view._list.insert_child_after(replacement, rows[2])
    view.allocate(470, 460, -1, None)
    assert replacement.get_next_sibling() is rows[4]
    assert replacement.get_width() == rows[-1].get_width()
    assert rows[0].get_width() > rows[-1].get_width()
    adj.set_value(0)
    view.allocate(470, 460, -1, None)
    assert rows[0].get_width() == rows[-1].get_width()
    assert adj.get_value() == 0


def test_resize_timeout_does_not_survive_shutdown(transcript):
    view, _, _ = transcript
    view.allocate(435, 440, -1, None)
    handle = view._list._settle_id
    assert handle
    view.shutdown()
    assert GLib.MainContext.default().find_source_by_id(handle) is None


def test_nothing_in_a_chat_keeps_the_window_wide():
    """A folder deep in the home, an address or a hash has no space to break at."""
    path = "/Users/alice/Library/Application Support/" + "/".join(["a-folder-with-a-long-name"] * 8)
    address = "https://example.com/" + "a-rather-long-part-of-an-address-" * 8
    text = "\n\n".join([
        f"# Heading with `{path}`", f"See {address} and `{path}`.", f"- {address}\n  - `{path}`", f"1. **{path}**",
        f"> {address}", f"> [!NOTE]\n> {address}", f"<details><summary>{address}</summary>\n\n{address}\n\n</details>",
        f"| {address} | b |\n|---|---|\n| `{path}` | {address} |", f"```bash\ncurl {address} -o '{path}'\n```",
    ])
    Adw.init()
    view = TranscriptView()
    try:
        view.show_live_session(path, "a-model-with-a-long-name-" * 6)
        view._list.append(render_markdown(text, cwd=path))
        assert view.measure(Gtk.Orientation.HORIZONTAL, -1).minimum <= 360
    finally:
        view.shutdown()


@pytest.mark.parametrize("width", (900, 500, 300))
def test_a_wide_table_shows_its_last_row(width):
    columns = 9
    line = "| " + " | ".join(["some words that wrap"] * columns) + " |"
    Adw.init()
    box = render_markdown("\n".join([line, "|" + "---|" * columns, *[line] * 4]))
    scroller = next(child for child in box if isinstance(child, Gtk.ScrolledWindow))
    box.allocate(width, box.measure(Gtk.Orientation.VERTICAL, width).natural, -1, None)
    table = scroller.get_child().get_child()
    ok, last = table.get_last_child().compute_bounds(scroller)
    assert ok and last.get_y() + last.get_height() <= scroller.get_height()
    assert table.get_width() >= 300  # scrolls sideways before the cells get unreadable
