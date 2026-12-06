"""Animated wheel scrolling: the glide, the target it picks, and the transcript pin.

Real GTK widgets, never mapped. ``advance()`` is driven with a fake frame
clock, so every assertion is about a known instant. The end-to-end path (a
real wheel event through the window's capture controller) is checked by the
interactive probe recorded in AGENTS/journal.md, because GTK 4 cannot
synthesise a scroll event from Python.
"""

from __future__ import annotations

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GtkSource", "5")
from gi.repository import Adw, GLib, Gtk

from helios.widgets import smooth_scroll
from helios.widgets.smooth_scroll import (
    JUMP_DURATION_US,
    JUMP_LEAD_PAGES,
    WHEEL_DURATION_US,
    advance,
    ease_out_cubic,
    glide_to_end,
    is_gliding,
    is_jumping_to_end,
    scroll_target,
    wheel,
    wheel_step,
)

if not Gtk.init_check():
    pytest.skip("no display available", allow_module_level=True)
Adw.init()

PAGE = 1000.0


def _scroller(*, upper: float = 10_000.0, value: float = 0.0, page: float = PAGE,
              vpolicy: Gtk.PolicyType = Gtk.PolicyType.AUTOMATIC) -> Gtk.ScrolledWindow:
    sw = Gtk.ScrolledWindow()
    sw.set_policy(Gtk.PolicyType.NEVER, vpolicy)
    sw.set_vadjustment(Gtk.Adjustment(value=value, lower=0, upper=upper,
                                      step_increment=10, page_increment=page, page_size=page))
    return sw


FRAME = 16_667


@pytest.fixture
def animating(monkeypatch):
    """Pretend the (never mapped) test views are on screen with animations on."""
    monkeypatch.setattr(smooth_scroll, "_can_animate", lambda _sw: True)


def _run_to_end(sw: Gtk.ScrolledWindow, start_us: int, duration_us: int) -> None:
    t = start_us
    while advance(sw, t) == GLib.SOURCE_CONTINUE:
        t += FRAME
        assert t <= start_us + duration_us, "glide overran its duration"


# ── The curve ──


def test_ease_out_cubic_starts_fast_and_lands_exactly():
    assert ease_out_cubic(0.0) == 0.0
    assert ease_out_cubic(1.0) == 1.0
    assert ease_out_cubic(-1.0) == 0.0 and ease_out_cubic(2.0) == 1.0
    samples = [ease_out_cubic(i / 10) for i in range(11)]
    assert samples == sorted(samples)
    assert ease_out_cubic(0.25) > 0.5, "an ease-out covers most of the way early"


# ── Wheel glides ──


def test_a_wheel_notch_glides_the_same_distance_gtk_jumps(animating):
    sw = _scroller()
    adj = sw.get_vadjustment()
    step = wheel_step(adj)
    assert step == pytest.approx(PAGE ** (2 / 3))

    assert wheel(sw, 1.0) is True
    assert adj.get_value() == 0.0, "nothing moves until the first frame"
    assert advance(sw, 1_000_000) == GLib.SOURCE_CONTINUE
    first = adj.get_value()
    assert 0.0 < first < step, "the first frame already moves: no stalled frame"
    assert advance(sw, 1_000_000 + WHEEL_DURATION_US // 2) == GLib.SOURCE_CONTINUE
    assert first < adj.get_value() < step
    assert advance(sw, 1_000_000 + WHEEL_DURATION_US) == GLib.SOURCE_REMOVE
    assert adj.get_value() == pytest.approx(step)
    assert not is_gliding(sw)


def test_quick_notches_add_up_and_never_stall(animating):
    sw = _scroller()
    adj = sw.get_vadjustment()
    step = wheel_step(adj)

    wheel(sw, 1.0)
    advance(sw, 0)
    advance(sw, FRAME)
    before = adj.get_value()
    wheel(sw, 1.0)  # second notch lands mid-glide
    # Outside a frame the clock already reads the next frame's time, so that
    # first frame after the retarget is where a stall would show.
    advance(sw, 2 * FRAME)
    assert adj.get_value() > before, "a retarget must not spend a frame standing still"
    _run_to_end(sw, 3 * FRAME, WHEEL_DURATION_US)

    assert adj.get_value() == pytest.approx(2 * step)


def test_a_wheel_at_the_edge_is_left_to_gtk(animating):
    sw = _scroller(value=0.0)
    assert wheel(sw, -1.0) is False
    assert not is_gliding(sw)


def test_a_glide_stops_at_the_end_of_the_content(animating):
    sw = _scroller(upper=2_000.0, value=950.0)
    adj = sw.get_vadjustment()
    wheel(sw, 5.0)
    _run_to_end(sw, 0, WHEEL_DURATION_US)
    assert adj.get_value() == pytest.approx(1_000.0)


def test_anything_else_moving_the_view_ends_the_glide(animating):
    sw = _scroller()
    adj = sw.get_vadjustment()
    wheel(sw, 3.0)
    advance(sw, 0)
    advance(sw, 40_000)

    adj.set_value(500.0)  # scrollbar drag, keyboard, touchpad...
    assert advance(sw, 80_000) == GLib.SOURCE_REMOVE
    assert adj.get_value() == 500.0
    assert not is_gliding(sw)


def test_a_notch_after_an_outside_move_starts_from_the_new_place(animating):
    sw = _scroller(value=1_000.0)
    adj = sw.get_vadjustment()
    wheel(sw, 3.0)
    advance(sw, 0)

    adj.set_value(5_000.0)  # moved by something else; no frame has seen it yet
    wheel(sw, 1.0)
    _run_to_end(sw, FRAME, WHEEL_DURATION_US)

    assert adj.get_value() == pytest.approx(5_000.0 + wheel_step(adj))


def test_an_unmapped_view_is_left_to_gtk():
    sw = _scroller()
    assert wheel(sw, 1.0) is False, "no frame clock: GTK's instant step is the fallback"
    assert not is_gliding(sw)


# ── Jump to the end ──


def test_jump_from_far_back_cuts_close_then_glides_and_follows_growth(animating):
    sw = _scroller(upper=100_000.0)
    adj = sw.get_vadjustment()

    glide_to_end(sw)
    end = 100_000.0 - PAGE
    assert adj.get_value() == pytest.approx(end - JUMP_LEAD_PAGES * PAGE)
    assert is_jumping_to_end(sw)

    advance(sw, 0)
    advance(sw, JUMP_DURATION_US // 2)
    adj.set_upper(120_000.0)  # the reply keeps streaming in
    _run_to_end(sw, JUMP_DURATION_US // 2, JUMP_DURATION_US)

    assert adj.get_value() == pytest.approx(120_000.0 - PAGE)
    assert not is_jumping_to_end(sw)


def test_a_wheel_turn_up_takes_over_a_jump_and_goes_up(animating):
    sw = _scroller(upper=100_000.0)
    adj = sw.get_vadjustment()
    glide_to_end(sw)
    advance(sw, 0)
    interrupted_at = adj.get_value()

    wheel(sw, -1.0)
    assert is_gliding(sw) and not is_jumping_to_end(sw)
    _run_to_end(sw, FRAME, WHEEL_DURATION_US)
    assert adj.get_value() == pytest.approx(interrupted_at - wheel_step(adj)), (
        "a notch up mid-jump must go up from where the view is, not from the bottom"
    )


def test_jump_without_a_frame_clock_lands_at_once():
    sw = _scroller(upper=100_000.0)
    glide_to_end(sw)
    assert sw.get_vadjustment().get_value() == pytest.approx(100_000.0 - PAGE)
    assert not is_gliding(sw)


# ── Which view the wheel belongs to ──


def _nest(outer: Gtk.ScrolledWindow, *children: Gtk.Widget) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    for child in children:
        box.append(child)
    outer.set_child(box)
    return box


def test_content_scrolls_its_view():
    outer = _scroller()
    label = Gtk.Label(label="x")
    _nest(outer, label)
    assert scroll_target(label) is outer


def test_a_horizontal_code_block_passes_the_wheel_out():
    outer = _scroller()
    inner = Gtk.ScrolledWindow()
    inner.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
    label = Gtk.Label(label="code")
    inner.set_child(label)
    _nest(outer, inner)
    assert scroll_target(label) is outer


def test_a_nested_view_takes_the_wheel_only_when_it_can_scroll():
    outer = _scroller()
    short = _scroller(upper=PAGE)
    tall = _scroller(upper=5 * PAGE)
    short_label, tall_label = Gtk.Label(label="s"), Gtk.Label(label="t")
    short.set_child(short_label)
    tall.set_child(tall_label)
    _nest(outer, short, tall)
    assert scroll_target(short_label) is outer
    assert scroll_target(tall_label) is tall


def test_widgets_that_read_the_wheel_keep_it():
    outer = _scroller()
    scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 10, 1)
    spin = Gtk.SpinButton.new_with_range(0, 10, 1)
    _nest(outer, scale, spin)
    assert scroll_target(scale) is None
    assert scroll_target(spin.get_first_child()) is None


def test_scrollbars_scroll_their_view_vertically_only():
    sw = Gtk.ScrolledWindow()
    sw.set_policy(Gtk.PolicyType.ALWAYS, Gtk.PolicyType.ALWAYS)
    sw.set_vadjustment(Gtk.Adjustment(value=0, lower=0, upper=5 * PAGE, step_increment=10,
                                      page_increment=PAGE, page_size=PAGE))
    vrange = sw.get_vscrollbar().get_first_child()
    hrange = sw.get_hscrollbar().get_first_child()
    assert isinstance(vrange, Gtk.Range) and isinstance(hrange, Gtk.Range)
    assert scroll_target(vrange) is sw
    assert scroll_target(hrange) is None


def test_nothing_scrollable_means_no_target():
    assert scroll_target(Gtk.Label(label="x")) is None
    assert scroll_target(None) is None


def test_install_is_idempotent():
    window = Gtk.Window()
    smooth_scroll.install(window)
    smooth_scroll.install(window)
    controllers = window.observe_controllers()
    scrolls = [controllers.get_item(i) for i in range(controllers.get_n_items())
               if isinstance(controllers.get_item(i), Gtk.EventControllerScroll)]
    assert len(scrolls) == 1
    assert scrolls[0].get_propagation_phase() == Gtk.PropagationPhase.CAPTURE
    window.destroy()


def test_dialogs_shown_in_the_window_get_their_own_controller():
    """An open Adw.Dialog keeps wheel events from reaching the window's
    capture phase, so each dialog needs its own controller."""
    window = Adw.ApplicationWindow()
    smooth_scroll.install(window)
    dialog = Adw.Dialog()
    dialog.present(window)
    assert window.get_visible_dialog() is dialog
    assert getattr(dialog, smooth_scroll._INSTALLED_ATTR, False)
    dialog.force_close()
    window.destroy()


# ── The transcript's sticky bottom ──


@pytest.fixture
def transcript(animating):
    from helios.widgets.transcript_view import TranscriptView

    tv = TranscriptView()
    adj = tv._scroller.get_vadjustment()
    adj.configure(0, 0, 50_000, 10, 800, 800)
    yield tv, adj
    tv.shutdown()


def test_jump_to_latest_stays_pinned_while_it_glides(transcript):
    tv, adj = transcript
    adj.set_value(1_000)  # the user has scrolled far back
    assert not tv._pinned_to_bottom and tv._jump_btn.get_visible()

    tv._on_jump_to_bottom(tv._jump_btn)

    assert is_jumping_to_end(tv._scroller)
    assert tv._pinned_to_bottom and not tv._jump_btn.get_visible()
    advance(tv._scroller, 0)
    advance(tv._scroller, JUMP_DURATION_US // 3)
    assert tv._pinned_to_bottom and not tv._jump_btn.get_visible()
    _run_to_end(tv._scroller, JUMP_DURATION_US // 3, JUMP_DURATION_US)
    assert adj.get_value() == pytest.approx(50_000 - 800)
    assert tv._pinned_to_bottom


def test_moving_the_view_mid_jump_ends_it_and_unpins(transcript):
    tv, adj = transcript
    adj.set_value(1_000)
    tv._on_jump_to_bottom(tv._jump_btn)
    advance(tv._scroller, 0)

    adj.set_value(10_000)  # a scrollbar drag or Page Up, mid-jump
    assert not is_gliding(tv._scroller)
    assert not tv._pinned_to_bottom and tv._jump_btn.get_visible()

    adj.set_upper(51_000)  # more of the reply streams in
    assert adj.get_value() == 10_000, "content growth must not drag the view back down"


def test_a_follow_queued_mid_jump_respects_a_later_scroll_away(transcript):
    tv, adj = transcript
    adj.set_value(1_000)
    tv._on_jump_to_bottom(tv._jump_btn)
    advance(tv._scroller, 0)
    adj.set_upper(51_000)  # growth while pinned queues the sticky-bottom follow

    adj.set_value(10_000)  # the user scrolls away before that idle runs
    tv._follow_end(adj)  # the queued idle

    assert adj.get_value() == 10_000
    assert not tv._pinned_to_bottom


def test_streaming_does_not_snap_back_a_wheel_glide(transcript):
    tv, adj = transcript
    adj.set_value(50_000 - 800)
    assert tv._pinned_to_bottom

    wheel(tv._scroller, -3.0)
    advance(tv._scroller, 0)
    advance(tv._scroller, 16_000)
    adj.set_upper(51_000)  # a streamed chunk lands mid-glide
    before = adj.get_value()
    tv._follow_end(adj)  # the sticky-bottom idle that growth queues
    assert adj.get_value() == before, "follow must not yank the view back down"
    assert is_gliding(tv._scroller)

    _run_to_end(tv._scroller, 16_000, WHEEL_DURATION_US)
    assert adj.get_value() == pytest.approx(50_000 - 800 - 3 * wheel_step(adj))
    assert not tv._pinned_to_bottom and tv._jump_btn.get_visible()


def test_landing_scroll_cancels_a_glide(transcript):
    tv, adj = transcript
    adj.set_value(10_000)
    wheel(tv._scroller, 2.0)
    tv._scroll_to_end_now(adj)
    assert not is_gliding(tv._scroller)
    assert adj.get_value() == pytest.approx(50_000 - 800)
