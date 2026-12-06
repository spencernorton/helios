"""Animated mouse-wheel scrolling for every scrolled view in a window.

GTK 4 moves a ``Gtk.ScrolledWindow`` a whole wheel step (``page_size ** 2/3``
pixels) the instant a mouse-wheel detent arrives, so wheel scrolling jumps
while a touchpad glides. ``install()`` puts one capture-phase scroll
controller on a window. It sees each wheel event before any widget does, finds
the scrolled window GTK would have moved, and eases that window's vertical
adjustment to the same destination over a few frames.

What is left to GTK, unchanged:

* touchpads, tablets and kinetic flings (``Gdk.ScrollUnit.SURFACE``), which
  GTK already moves smoothly;
* horizontal wheels and Shift/Ctrl/Alt/Super + wheel (sideways scroll, zoom);
* widgets that read the wheel themselves: scales, spin buttons, carousels,
  tab bars, the terminal (VTE) and the browser (WebKit);
* popovers, which are separate surfaces;
* everything, when the system turns animations off (``gtk-enable-animations``).

A wheel glide yields as soon as anything else moves the adjustment (a
scrollbar drag, the keyboard, a touchpad, code), so it never fights the user.
``glide_to_end()`` is the programmatic form, used by the transcript's
"Jump to latest" button.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

# Wheel glides are short: long enough to read as motion, short enough that a
# notch still feels immediate. Browsers use 100-200 ms for the same thing.
WHEEL_DURATION_US = 160_000
# "Jump to latest" travels further, so it gets a little longer.
JUMP_DURATION_US = 280_000
# A jump from far back cuts to this many pages above the end and glides the
# rest, so a long transcript is not a blur and arrives in the same time.
JUMP_LEAD_PAGES = 2.0

# Movement smaller than this is rounding, not someone else scrolling.
_EXTERNAL_MOVE_SLACK = 1.0
# A glide's first frame counts as one frame in. Outside a frame, GTK reports
# the time of the frame about to be drawn (Wayland), so a glide timed from the
# event would spend its first frame standing still: one visible stall per
# notch during a fast spin.
_FIRST_FRAME_US = 16_667

_MODIFIERS = (
    Gdk.ModifierType.SHIFT_MASK
    | Gdk.ModifierType.CONTROL_MASK
    | Gdk.ModifierType.ALT_MASK
    | Gdk.ModifierType.SUPER_MASK
    | Gdk.ModifierType.META_MASK
)

# Widgets that consume the wheel themselves, by GType name so Helios does not
# have to load VTE or WebKit just to recognise them.
_NATIVE_WHEEL_TYPE_NAMES = frozenset({"VteTerminal", "WebKitWebView"})

_INSTALLED_ATTR = "_helios_smooth_scroll"
_GLIDE_ATTR = "_helios_glide"


def ease_out_cubic(t: float) -> float:
    """Fast start, gentle stop. ``t`` is clamped to [0, 1]."""
    t = min(1.0, max(0.0, t))
    return 1.0 - (1.0 - t) ** 3


class _Glide:
    """One scrolled window's animation in flight."""

    __slots__ = (
        "origin", "target", "start_us", "duration_us", "track_end", "jump", "writing", "last_set", "tick_id",
    )

    def __init__(self) -> None:
        self.origin = 0.0
        self.target = 0.0
        # Set by the first frame after a (re)start; see _FIRST_FRAME_US.
        self.start_us: int | None = None
        self.duration_us = WHEEL_DURATION_US
        # Follow the live end of the content rather than a fixed value, so a
        # glide to the bottom of a growing transcript arrives at the bottom.
        self.track_end = False
        # Started by glide_to_end() rather than the wheel.
        self.jump = False
        # True only while the glide itself is setting the adjustment, so a
        # value-changed handler can tell its frames from everyone else's.
        self.writing = False
        self.last_set = 0.0
        self.tick_id = 0

    def position(self, now_us: int, end: float) -> tuple[float, bool]:
        """Value at ``now_us`` and whether the glide is finished."""
        target = end if self.track_end else self.target
        if self.start_us is None:
            self.start_us = now_us - _FIRST_FRAME_US
        if self.duration_us <= 0:
            return target, True
        t = (now_us - self.start_us) / self.duration_us
        if t >= 1.0:
            return target, True
        return self.origin + (target - self.origin) * ease_out_cubic(t), False


# ── Public API ──


def install(window: Gtk.Window) -> None:
    """Give every scrolled view in ``window`` animated wheel scrolling. Idempotent.

    Covers the libadwaita dialogs the window shows as well: while one is open,
    wheel events over it stop at the dialog and never reach the window's
    capture phase (measured on libadwaita 1.9 with the Settings dialog), so
    each dialog gets its own controller as it appears.
    """
    if getattr(window, _INSTALLED_ATTR, False):
        return
    _add_controller(window)
    if hasattr(window, "get_visible_dialog"):  # Adw.Window / Adw.ApplicationWindow
        window.connect("notify::visible-dialog", _on_visible_dialog)
        _on_visible_dialog(window, None)


def is_gliding(scroller: Gtk.ScrolledWindow) -> bool:
    """Whether a glide (wheel or jump) is moving ``scroller`` right now."""
    return getattr(scroller, _GLIDE_ATTR, None) is not None


def is_jumping_to_end(scroller: Gtk.ScrolledWindow) -> bool:
    """Whether a ``glide_to_end()`` is still on its way to the bottom."""
    glide = getattr(scroller, _GLIDE_ATTR, None)
    return glide is not None and glide.jump


def is_jump_frame(scroller: Gtk.ScrolledWindow) -> bool:
    """Whether the value change being handled right now is a ``glide_to_end()``
    frame, as opposed to the user or other code moving the view mid-jump.
    The final frame does not count: the jump is over by then."""
    glide = getattr(scroller, _GLIDE_ATTR, None)
    return glide is not None and glide.jump and glide.writing


def cancel(scroller: Gtk.ScrolledWindow) -> None:
    """Stop any glide where it is. Safe to call when none is running."""
    glide = getattr(scroller, _GLIDE_ATTR, None)
    if glide is None:
        return
    _drop(scroller)
    if glide.tick_id:
        try:
            scroller.remove_tick_callback(glide.tick_id)
        except Exception:
            pass


def glide_to_end(scroller: Gtk.ScrolledWindow) -> None:
    """Scroll to the bottom, animated when animations are on.

    The glide follows the end as content grows, and from far back it cuts to
    ``JUMP_LEAD_PAGES`` pages above the end first.
    """
    adj = scroller.get_vadjustment()
    if adj is None:
        return
    end = adj.get_upper() - adj.get_page_size()
    if not _can_animate(scroller) or end - adj.get_value() <= 0.5:
        cancel(scroller)
        adj.set_value(end)
        return
    # Mark the glide before moving anything, so a value-changed handler that
    # asks is_jumping_to_end() during the lead cut already gets True.
    glide = _ensure_glide(scroller)
    glide.jump = True
    glide.track_end = True
    lead = adj.get_page_size() * JUMP_LEAD_PAGES
    if end - adj.get_value() > lead:
        _write(glide, adj, end - lead)
    _restart(glide, adj, end, JUMP_DURATION_US)


def wheel(scroller: Gtk.ScrolledWindow, detents: float) -> bool:
    """Glide ``scroller`` by ``detents`` wheel steps (negative is up).

    Returns False, leaving the event to GTK, when there is nowhere to go (the
    view is at that edge with no glide running, so GTK can show its edge
    effect) or the window cannot animate right now.
    """
    adj = scroller.get_vadjustment()
    if adj is None or detents == 0 or not _can_animate(scroller):
        return False
    lower = adj.get_lower()
    end = adj.get_upper() - adj.get_page_size()
    glide = getattr(scroller, _GLIDE_ATTR, None)
    if glide is not None and abs(adj.get_value() - glide.last_set) > _EXTERNAL_MOVE_SLACK:
        # Something else moved the view since the glide's last frame and no
        # frame has noticed yet. Its target is stale: start over from here.
        cancel(scroller)
        glide = None
    if glide is None or glide.jump:
        # Interrupting a jump steers from where the view is, not from the
        # bottom it was heading for: early in a jump, a notch up measured
        # from the end would still land below the view.
        base = adj.get_value()
    elif glide.track_end:
        base = end
    else:
        base = glide.target
    target = min(end, max(lower, base + detents * wheel_step(adj)))
    if glide is None and abs(target - adj.get_value()) < 0.5:
        return False
    glide = _ensure_glide(scroller)
    # A wheel turn takes over from a jump: the user is steering now.
    glide.jump = False
    glide.track_end = target >= end
    _restart(glide, adj, target, WHEEL_DURATION_US)
    return True


def wheel_step(adj: Gtk.Adjustment) -> float:
    """GTK's own distance for one wheel detent, so a notch goes as far as before."""
    return max(1.0, adj.get_page_size()) ** (2.0 / 3.0)


def scroll_target(widget: Gtk.Widget | None) -> Gtk.ScrolledWindow | None:
    """The scrolled window a vertical wheel over ``widget`` should move, or None
    when the wheel belongs to something else (or nothing can scroll).

    Walks up from the widget under the pointer. The innermost scrolled window
    that can actually scroll vertically wins, so a horizontal-only code block
    or a short nested list passes the wheel to the view around it.
    """
    while widget is not None:
        if isinstance(widget, Gtk.ScrolledWindow):
            if _can_scroll_vertically(widget):
                return widget
        elif isinstance(widget, Gtk.Range):
            # A scrollbar's trough and slider are a Gtk.Range inside a
            # Gtk.Scrollbar. A vertical one scrolls its own view (walk on up
            # to it); a horizontal one turns the wheel sideways, so keep GTK's.
            # Any other range is a slider that reads the wheel itself.
            parent = widget.get_parent()
            if not (isinstance(parent, Gtk.Scrollbar) and parent.get_orientation() == Gtk.Orientation.VERTICAL):
                return None
        elif _reads_wheel_itself(widget):
            return None
        widget = widget.get_parent()
    return None


# ── Internals ──


def _add_controller(widget: Gtk.Widget) -> None:
    if getattr(widget, _INSTALLED_ATTR, False):
        return
    controller = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.BOTH_AXES)
    controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    controller.connect("scroll", _on_scroll)
    widget.add_controller(controller)
    setattr(widget, _INSTALLED_ATTR, True)


def _on_visible_dialog(window: Gtk.Window, _pspec) -> None:
    dialog = window.get_visible_dialog()
    if dialog is not None:
        _add_controller(dialog)


def _on_scroll(controller: Gtk.EventControllerScroll, dx: float, dy: float) -> bool:
    if dy == 0.0 or dx != 0.0:
        return False
    if controller.get_unit() != Gdk.ScrollUnit.WHEEL:
        return False
    if controller.get_current_event_state() & _MODIFIERS:
        return False
    owner = controller.get_widget()
    if owner is None or not Adw.get_enable_animations(owner):
        return False
    # The owner is a window or a dialog inside one; pointer coordinates
    # belong to the window's surface either way.
    native = owner.get_native()
    if native is None:
        return False
    scroller = scroll_target(_widget_under_pointer(controller, native))
    if scroller is None:
        return False
    return wheel(scroller, dy)


def _widget_under_pointer(controller: Gtk.EventController, root: Gtk.Native) -> Gtk.Widget | None:
    event = controller.get_current_event()
    if event is None:
        return None
    surface = root.get_surface()
    # A popover is its own surface; its coordinates mean nothing here.
    if surface is None or event.get_surface() != surface:
        return None
    ok, x, y = event.get_position()
    if not ok:
        # Scroll events carry no position (measured on GTK 4.22: get_position
        # returns False). GTK routes them by where the pointer is, so ask the
        # surface the same question. Use the seat's logical pointer, not the
        # event's device: on X11 that can be a physical device, and querying
        # one raises XI_BadDevice.
        seat = surface.get_display().get_default_seat()
        pointer = seat.get_pointer() if seat is not None else None
        if pointer is None:
            return None
        ok, x, y, _mask = surface.get_device_position(pointer)
        if not ok:
            return None
    off_x, off_y = root.get_surface_transform()
    return root.pick(x - off_x, y - off_y, Gtk.PickFlags.DEFAULT)


def _can_scroll_vertically(scroller: Gtk.ScrolledWindow) -> bool:
    _hpolicy, vpolicy = scroller.get_policy()
    if vpolicy == Gtk.PolicyType.NEVER:
        return False
    adj = scroller.get_vadjustment()
    return adj is not None and adj.get_upper() - adj.get_lower() - adj.get_page_size() > 0.5


def _reads_wheel_itself(widget: Gtk.Widget) -> bool:
    if isinstance(widget, (Gtk.SpinButton, Adw.Carousel, Adw.TabBar)):
        return True
    for cls in type(widget).__mro__:
        gtype = getattr(cls, "__gtype__", None)
        if gtype is not None and gtype.name in _NATIVE_WHEEL_TYPE_NAMES:
            return True
    return False


def _can_animate(scroller: Gtk.ScrolledWindow) -> bool:
    """On screen, with a frame clock, and animations on."""
    return (
        scroller.get_mapped()
        and scroller.get_frame_clock() is not None
        and Adw.get_enable_animations(scroller)
    )


def _ensure_glide(scroller: Gtk.ScrolledWindow) -> _Glide:
    glide = getattr(scroller, _GLIDE_ATTR, None)
    if glide is None:
        glide = _Glide()
        setattr(scroller, _GLIDE_ATTR, glide)
        glide.tick_id = scroller.add_tick_callback(_on_tick)
    return glide


def _restart(glide: _Glide, adj: Gtk.Adjustment, target: float, duration_us: int) -> None:
    glide.origin = adj.get_value()
    glide.last_set = glide.origin
    glide.target = target
    glide.start_us = None
    glide.duration_us = duration_us


def _write(glide: _Glide, adj: Gtk.Adjustment, value: float) -> None:
    glide.writing = True
    try:
        adj.set_value(value)
    finally:
        glide.writing = False


def _drop(scroller: Gtk.ScrolledWindow) -> None:
    if getattr(scroller, _GLIDE_ATTR, None) is not None:
        setattr(scroller, _GLIDE_ATTR, None)


def _on_tick(scroller: Gtk.ScrolledWindow, clock: Gdk.FrameClock) -> bool:
    return advance(scroller, clock.get_frame_time())


def advance(scroller: Gtk.ScrolledWindow, now_us: int) -> bool:
    """Move one frame. Returns GLib.SOURCE_CONTINUE while the glide runs.

    The tick callback; tests drive it directly with a fake clock.
    """
    glide = getattr(scroller, _GLIDE_ATTR, None)
    adj = scroller.get_vadjustment()
    if glide is None or adj is None:
        return GLib.SOURCE_REMOVE
    if abs(adj.get_value() - glide.last_set) > _EXTERNAL_MOVE_SLACK:
        # Someone else moved the view since the last frame. Theirs wins.
        _drop(scroller)
        return GLib.SOURCE_REMOVE
    end = adj.get_upper() - adj.get_page_size()
    value, done = glide.position(now_us, end)
    if done:
        # Drop first: handlers reacting to the final value-changed see the
        # glide as over.
        _drop(scroller)
        adj.set_value(value)
        return GLib.SOURCE_REMOVE
    _write(glide, adj, value)
    glide.last_set = adj.get_value()
    return GLib.SOURCE_CONTINUE
