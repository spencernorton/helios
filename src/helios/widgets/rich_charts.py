"""Native Cairo data charts and Mermaid flowchart/sequence diagram renderers.

All drawing runs natively in GTK4 + Cairo + PangoCairo with zero network calls,
zero WebKit overhead, automatic Adwaita dark/light + system accent tracking
(via one module-level WeakSet), and reduced-motion support.
"""

from __future__ import annotations

import math
import weakref

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Adw, Gtk, Pango, PangoCairo  # noqa: E402

from helios.backend.rich_chat import ChartBlock, MermaidDiagram, MermaidNode  # noqa: E402
from helios.desktop import TEXT_FONT  # noqa: E402
from helios.widgets._clipboard import copy_text_with_feedback  # noqa: E402
from helios.widgets._signals import weak_callback  # noqa: E402
from helios.widgets._motion import BASE_MS, SLOW_MS  # noqa: E402
from helios.widgets.code_block import CodeBlock  # noqa: E402

# --- Centralized theme tracking (WeakSet; never leak closures per widget) ---

_CANVAS_SUBSCRIBERS: weakref.WeakSet[Gtk.DrawingArea] = weakref.WeakSet()
_THEME_WIRED = False


def _on_style_changed(*_args) -> None:
    for area in list(_CANVAS_SUBSCRIBERS):
        try:
            area.queue_draw()
        except Exception:
            pass


def _subscribe_theme(area: Gtk.DrawingArea) -> None:
    global _THEME_WIRED
    if not _THEME_WIRED:
        sm = Adw.StyleManager.get_default()
        sm.connect("notify::dark", _on_style_changed)
        if hasattr(sm, "get_accent_color_rgba"):
            try:
                sm.connect("notify::accent-color-rgba", _on_style_changed)
            except TypeError:
                pass
        _THEME_WIRED = True
    _CANVAS_SUBSCRIBERS.add(area)


def _animations_enabled() -> bool:
    settings = Gtk.Settings.get_default()
    if settings is None:
        return False
    try:
        return bool(settings.get_property("gtk-enable-animations"))
    except Exception:
        return False


def _palette() -> dict[str, tuple[float, float, float]]:
    sm = Adw.StyleManager.get_default()
    dark = bool(sm.get_dark())
    accent = (0.38, 0.64, 0.98) if dark else (0.16, 0.44, 0.84)
    if hasattr(sm, "get_accent_color_rgba"):
        try:
            rgba = sm.get_accent_color_rgba()
            if rgba is not None:
                accent = (rgba.red, rgba.green, rgba.blue)
        except Exception:
            pass
    if dark:
        return {
            "fg": (0.93, 0.93, 0.95),
            "muted": (0.64, 0.65, 0.70),
            "grid": (1.0, 1.0, 1.0),
            "surface": (0.16, 0.16, 0.19),
            "node_bg": (0.20, 0.21, 0.25),
            "node_border": (0.36, 0.38, 0.45),
            "accent": accent,
            "success": (0.34, 0.80, 0.56),
            "warning": (0.96, 0.75, 0.26),
            "error": (0.95, 0.42, 0.42),
            "purple": (0.68, 0.45, 0.96),
            "cyan": (0.28, 0.76, 0.88),
        }
    return {
        "fg": (0.14, 0.15, 0.18),
        "muted": (0.42, 0.44, 0.49),
        "grid": (0.0, 0.0, 0.0),
        "surface": (0.98, 0.98, 0.99),
        "node_bg": (0.95, 0.96, 0.98),
        "node_border": (0.72, 0.75, 0.81),
        "accent": accent,
        "success": (0.16, 0.58, 0.36),
        "warning": (0.78, 0.50, 0.06),
        "error": (0.80, 0.20, 0.22),
        "purple": (0.50, 0.26, 0.82),
        "cyan": (0.08, 0.52, 0.68),
    }


def _tone_rgb(tone: str, pal: dict[str, tuple[float, float, float]], idx: int) -> tuple[float, float, float]:
    if tone in {"accent", "blue", "primary"}:
        return pal["accent"]
    if tone in {"success", "green", "ok", "good"}:
        return pal["success"]
    if tone in {"warning", "amber", "yellow", "warn"}:
        return pal["warning"]
    if tone in {"error", "red", "danger", "fail"}:
        return pal["error"]
    if tone in {"purple", "violet", "working"}:
        return pal["purple"]
    if tone in {"cyan", "teal"}:
        return pal["cyan"]
    if tone.startswith("#") and len(tone) == 7:
        try:
            return (
                int(tone[1:3], 16) / 255.0,
                int(tone[3:5], 16) / 255.0,
                int(tone[5:7], 16) / 255.0,
            )
        except ValueError:
            pass
    cycle = (pal["accent"], pal["success"], pal["cyan"], pal["purple"], pal["warning"])
    return cycle[idx % len(cycle)]


def _rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    if w <= 0 or h <= 0:
        return
    r = max(0.0, min(r, w / 2.0, h / 2.0))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _format_num(value: float, unit: str = "") -> str:
    if abs(value - round(value)) < 1e-6:
        s = f"{int(round(value)):,}"
    elif abs(value) >= 100:
        s = f"{value:,.1f}"
    else:
        s = f"{value:,.2f}".rstrip("0").rstrip(".")
    if not unit:
        return s
    return f"{s}{unit}" if unit.startswith(("%", "°")) else f"{s} {unit}"


def _pango_layout(
    cr: cairo.Context,
    text: str,
    *,
    size_pt: float = 9.5,
    bold: bool = False,
    max_width: int = -1,
    align: Pango.Alignment = Pango.Alignment.LEFT,
) -> Pango.Layout:
    layout = PangoCairo.create_layout(cr)
    desc = Pango.FontDescription.from_string(
        f"{TEXT_FONT} {'Bold ' if bold else ''}{size_pt:.1f}"
    )
    layout.set_font_description(desc)
    layout.set_alignment(align)
    if max_width > 0:
        layout.set_width(max_width * Pango.SCALE)
        layout.set_ellipsize(Pango.EllipsizeMode.END)
    layout.set_text(text, -1)
    return layout


def _show_centered_layout(
    cr: cairo.Context,
    layout: Pango.Layout,
    cx: float,
    y: float,
    *,
    box_width: float = 0.0,
) -> None:
    """Draw a centered Pango layout accurately whether or not wrap width is set."""
    if box_width > 0:
        cr.move_to(cx - box_width / 2.0, y)
    else:
        lw, _lh = layout.get_pixel_size()
        cr.move_to(cx - lw / 2.0, y)
    PangoCairo.show_layout(cr, layout)


# --- Native Cairo Chart Card ------------------------------------------------


class ChartCard(Gtk.Box):
    """Smooth, theme-aware Cairo chart card (hbar, bar, line, progress)."""

    def __init__(self, block: ChartBlock) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-chart-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)
        self._block = block

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("helios-rich-header")

        icon = Gtk.Image.new_from_icon_name("utilities-system-monitor-symbolic")
        icon.set_pixel_size(15)
        icon.add_css_class("dim-label")
        header.append(icon)

        title_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title_col.set_hexpand(True)
        title_lbl = Gtk.Label(label=block.title or "Chart", xalign=0)
        title_lbl.add_css_class("caption-heading")
        title_lbl.set_ellipsize(3)
        title_col.append(title_lbl)
        if block.subtitle:
            sub = Gtk.Label(label=block.subtitle, xalign=0)
            sub.add_css_class("caption")
            sub.add_css_class("dim-label")
            sub.set_ellipsize(3)
            title_col.append(sub)
        header.append(title_col)

        copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        copy_btn.add_css_class("flat")
        copy_btn.add_css_class("circular")
        copy_btn.set_tooltip_text("Copy chart data")
        summary_lines = [
            f"{it.label}: {_format_num(it.value, block.unit)}" for it in block.items
        ]
        copy_btn.connect(
            "clicked",
            lambda btn, text="\n".join(summary_lines): copy_text_with_feedback(btn, text),
        )
        header.append(copy_btn)
        self.append(header)

        self._canvas = _ChartCanvas(block)
        self.append(self._canvas)


class _ChartCanvas(Gtk.DrawingArea):
    def __init__(self, block: ChartBlock) -> None:
        super().__init__()
        self._block = block
        self._hover_idx: int = -1
        self._progress: float = 1.0
        self._anim_start_us: int = 0
        self._tick_id: int = 0
        self._animated_once = False
        self.set_hexpand(True)
        self.set_content_height(self._preferred_height())
        self.set_draw_func(weak_callback(self, type(self)._on_draw))
        _subscribe_theme(self)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", weak_callback(self, type(self)._on_motion))
        motion.connect("leave", weak_callback(self, type(self)._on_leave))
        self.add_controller(motion)

        self.connect("map", weak_callback(self, type(self)._on_map))
        self.connect("unmap", weak_callback(self, type(self)._on_unmap))

    def _preferred_height(self) -> int:
        n = max(1, len(self._block.items))
        if self._block.chart_type == "hbar":
            return min(440, max(84, 24 + n * 34))
        if self._block.chart_type == "progress":
            return min(460, max(88, 20 + n * 44))
        return 216

    def _on_map(self, _w) -> None:
        if self._animated_once or not _animations_enabled():
            self._progress = 1.0
            self.queue_draw()
            return
        self._animated_once = True
        self._progress = 0.0
        self._anim_start_us = 0
        self._tick_id = self.add_tick_callback(self._on_tick)

    def _on_unmap(self, _w) -> None:
        if self._tick_id:
            try:
                self.remove_tick_callback(self._tick_id)
            except Exception:
                pass
            self._tick_id = 0
        self._progress = 1.0

    def _on_tick(self, _widget, clock) -> bool:
        now = clock.get_frame_time()
        if self._anim_start_us == 0:
            self._anim_start_us = now
        elapsed_ms = (now - self._anim_start_us) / 1000.0
        t = min(1.0, max(0.0, elapsed_ms / float(SLOW_MS)))
        # Cubic ease-out
        self._progress = 1.0 - (1.0 - t) ** 3
        self.queue_draw()
        if t >= 1.0:
            self._tick_id = 0
            return False
        return True

    def _on_motion(self, _ctrl, x: float, y: float) -> None:
        w = max(1, self.get_width())
        h = max(1, self.get_height())
        n = len(self._block.items)
        if n == 0:
            return
        idx = -1
        if self._block.chart_type == "hbar":
            row_h = 34.0
            i = int((y - 12.0) // row_h)
            if 0 <= i < n:
                idx = i
        elif self._block.chart_type == "progress":
            row_h = 44.0
            i = int((y - 10.0) // row_h)
            if 0 <= i < n:
                idx = i
        else:
            pad_l, pad_r = 24.0, 24.0
            usable = max(1.0, w - pad_l - pad_r)
            if pad_l <= x <= w - pad_r and 8 <= y <= h - 8:
                i = int(((x - pad_l) / usable) * n)
                idx = max(0, min(n - 1, i))
        if idx != self._hover_idx:
            self._hover_idx = idx
            if 0 <= idx < n:
                it = self._block.items[idx]
                tip = f"{it.label}: {_format_num(it.value, self._block.unit)}"
                if it.subtitle:
                    tip += f" ({it.subtitle})"
                self.set_tooltip_text(tip)
            else:
                self.set_tooltip_text(None)
            self.queue_draw()

    def _on_leave(self, _ctrl) -> None:
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.set_tooltip_text(None)
            self.queue_draw()

    def _max_scale(self) -> float:
        vals = [max(0.0, it.value) for it in self._block.items]
        peak = max(vals) if vals else 1.0
        if self._block.max_value is not None and self._block.max_value > 0:
            return max(self._block.max_value, peak)
        return peak if peak > 0 else 1.0

    def _on_draw(self, _area, cr: cairo.Context, width: int, height: int) -> None:
        if width <= 0 or height <= 0 or not self._block.items:
            return
        pal = _palette()
        kind = self._block.chart_type
        if kind == "hbar":
            self._draw_hbar(cr, width, height, pal)
        elif kind == "progress":
            self._draw_progress(cr, width, height, pal)
        elif kind == "line":
            self._draw_line(cr, width, height, pal)
        else:
            self._draw_bar(cr, width, height, pal)

    def _draw_hbar(self, cr: cairo.Context, width: int, _height: int, pal: dict) -> None:
        items = self._block.items
        max_v = self._max_scale()
        pad_x = 14.0
        y = 12.0
        row_h = 34.0
        label_w = min(160.0, max(90.0, width * 0.28))
        val_w = 78.0
        bar_x = pad_x + label_w + 10.0
        bar_w = max(40.0, width - bar_x - val_w - pad_x)
        bar_h = 14.0

        for idx, it in enumerate(items):
            is_hover = idx == self._hover_idx
            if is_hover:
                _rounded_rect(cr, pad_x - 6, y - 2, width - (pad_x - 6) * 2, row_h - 4, 7)
                cr.set_source_rgba(*pal["grid"], 0.05)
                cr.fill()

            lbl = _pango_layout(cr, it.label, size_pt=9.3, bold=is_hover, max_width=int(label_w))
            _lw, lh = lbl.get_pixel_size()
            cr.set_source_rgba(*pal["fg"], 0.92 if is_hover else 0.84)
            cr.move_to(pad_x, y + (row_h - lh) / 2.0 - 2.0)
            PangoCairo.show_layout(cr, lbl)

            by = y + (row_h - bar_h) / 2.0 - 2.0
            _rounded_rect(cr, bar_x, by, bar_w, bar_h, 6.0)
            cr.set_source_rgba(*pal["grid"], 0.07)
            cr.fill()

            frac = max(0.0, min(1.0, it.value / max_v)) * self._progress
            fill_w = max(4.0 if it.value > 0 else 0.0, bar_w * frac)
            if fill_w > 0:
                rgb = _tone_rgb(it.color, pal, idx)
                _rounded_rect(cr, bar_x, by, fill_w, bar_h, 6.0)
                cr.set_source_rgba(*rgb, 0.96 if is_hover else 0.82)
                cr.fill()

            vtxt = _format_num(it.value, self._block.unit)
            vlbl = _pango_layout(
                cr, vtxt, size_pt=9.0, bold=True, max_width=int(val_w),
                align=Pango.Alignment.RIGHT,
            )
            _vw, vh = vlbl.get_pixel_size()
            cr.set_source_rgba(*pal["fg"], 0.92 if is_hover else 0.78)
            cr.move_to(width - pad_x - val_w, y + (row_h - vh) / 2.0 - 2.0)
            PangoCairo.show_layout(cr, vlbl)
            y += row_h

    def _draw_progress(self, cr: cairo.Context, width: int, _height: int, pal: dict) -> None:
        items = self._block.items
        max_v = self._max_scale()
        pad_x = 14.0
        y = 10.0
        row_h = 44.0
        track_w = max(60.0, width - pad_x * 2)

        for idx, it in enumerate(items):
            is_hover = idx == self._hover_idx
            if is_hover:
                _rounded_rect(cr, pad_x - 6, y - 2, width - (pad_x - 6) * 2, row_h - 4, 7)
                cr.set_source_rgba(*pal["grid"], 0.05)
                cr.fill()

            lbl = _pango_layout(cr, it.label, size_pt=9.3, bold=is_hover, max_width=int(track_w - 86))
            cr.set_source_rgba(*pal["fg"], 0.92)
            cr.move_to(pad_x, y + 2)
            PangoCairo.show_layout(cr, lbl)

            vtxt = _format_num(it.value, self._block.unit)
            vlbl = _pango_layout(cr, vtxt, size_pt=9.0, bold=True, max_width=84, align=Pango.Alignment.RIGHT)
            cr.set_source_rgba(*pal["muted"], 0.95)
            cr.move_to(width - pad_x - 84, y + 2)
            PangoCairo.show_layout(cr, vlbl)

            ty = y + 23.0
            _rounded_rect(cr, pad_x, ty, track_w, 8.0, 4.0)
            cr.set_source_rgba(*pal["grid"], 0.08)
            cr.fill()

            frac = max(0.0, min(1.0, it.value / max_v)) * self._progress
            fw = max(4.0 if it.value > 0 else 0.0, track_w * frac)
            if fw > 0:
                rgb = _tone_rgb(it.color, pal, idx)
                _rounded_rect(cr, pad_x, ty, fw, 8.0, 4.0)
                cr.set_source_rgba(*rgb, 0.96 if is_hover else 0.85)
                cr.fill()
            y += row_h

    def _draw_bar(self, cr: cairo.Context, width: int, height: int, pal: dict) -> None:
        items = self._block.items
        n = len(items)
        max_v = self._max_scale()
        pad_l, pad_r, pad_t, pad_b = 20.0, 20.0, 28.0, 34.0
        plot_w = max(40.0, width - pad_l - pad_r)
        plot_h = max(40.0, height - pad_t - pad_b)

        # Hairline horizontal gridlines
        cr.set_line_width(1.0)
        for step in range(4):
            gy = pad_t + (plot_h * step / 3.0)
            cr.set_source_rgba(*pal["grid"], 0.07 if step < 3 else 0.14)
            cr.move_to(pad_l, gy + 0.5)
            cr.line_to(width - pad_r, gy + 0.5)
            cr.stroke()

        slot_w = plot_w / max(1, n)
        bar_w = min(46.0, max(12.0, slot_w * 0.58))
        for idx, it in enumerate(items):
            is_hover = idx == self._hover_idx
            cx = pad_l + slot_w * (idx + 0.5)
            frac = max(0.0, min(1.0, it.value / max_v)) * self._progress
            bh = max(3.0 if it.value > 0 else 0.0, plot_h * frac)
            bx = cx - bar_w / 2.0
            by = pad_t + plot_h - bh

            if is_hover:
                _rounded_rect(cr, cx - slot_w * 0.44, pad_t - 4, slot_w * 0.88, plot_h + 8, 8)
                cr.set_source_rgba(*pal["grid"], 0.045)
                cr.fill()

            rgb = _tone_rgb(it.color, pal, idx)
            _rounded_rect(cr, bx, by, bar_w, bh, min(6.0, bar_w / 3.0))
            cr.set_source_rgba(*rgb, 0.98 if is_hover else 0.82)
            cr.fill()

            # Value label above bar
            vtxt = _format_num(it.value, self._block.unit)
            vbox_w = int(max(36, slot_w))
            vlbl = _pango_layout(cr, vtxt, size_pt=8.4, bold=is_hover, max_width=vbox_w, align=Pango.Alignment.CENTER)
            _vw, vh = vlbl.get_pixel_size()
            cr.set_source_rgba(*pal["fg"], 0.94 if is_hover else 0.72)
            _show_centered_layout(cr, vlbl, cx, max(4.0, by - vh - 4.0), box_width=vbox_w)

            # X-axis label
            xbox_w = int(max(34, slot_w - 4))
            xlbl = _pango_layout(cr, it.label, size_pt=8.6, bold=is_hover, max_width=xbox_w, align=Pango.Alignment.CENTER)
            cr.set_source_rgba(*pal["muted"], 0.95)
            _show_centered_layout(cr, xlbl, cx, pad_t + plot_h + 8.0, box_width=xbox_w)

    def _draw_line(self, cr: cairo.Context, width: int, height: int, pal: dict) -> None:
        items = self._block.items
        n = len(items)
        max_v = self._max_scale()
        min_v = min(0.0, min(it.value for it in items))
        span = max(1e-6, max_v - min_v)
        pad_l, pad_r, pad_t, pad_b = 24.0, 24.0, 28.0, 34.0
        plot_w = max(40.0, width - pad_l - pad_r)
        plot_h = max(40.0, height - pad_t - pad_b)

        cr.set_line_width(1.0)
        for step in range(4):
            gy = pad_t + (plot_h * step / 3.0)
            cr.set_source_rgba(*pal["grid"], 0.07 if step < 3 else 0.14)
            cr.move_to(pad_l, gy + 0.5)
            cr.line_to(width - pad_r, gy + 0.5)
            cr.stroke()

        pts: list[tuple[float, float]] = []
        for idx, it in enumerate(items):
            x = pad_l + (plot_w / 2.0 if n == 1 else plot_w * idx / (n - 1))
            norm = (it.value - min_v) / span
            y = pad_t + plot_h - (plot_h * norm * self._progress)
            pts.append((x, y))

        accent = _tone_rgb(items[0].color, pal, 0)
        if len(pts) >= 2:
            # Soft vertical gradient area fill
            pat = cairo.LinearGradient(0, pad_t, 0, pad_t + plot_h)
            pat.add_color_stop_rgba(0, *accent, 0.24)
            pat.add_color_stop_rgba(1, *accent, 0.01)
            cr.move_to(pts[0][0], pad_t + plot_h)
            for px, py in pts:
                cr.line_to(px, py)
            cr.line_to(pts[-1][0], pad_t + plot_h)
            cr.close_path()
            cr.set_source(pat)
            cr.fill()

            cr.set_line_width(2.2)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_source_rgba(*accent, 0.95)
            cr.move_to(*pts[0])
            for px, py in pts[1:]:
                cr.line_to(px, py)
            cr.stroke()

        # Data nodes and labels
        label_stride = max(1, math.ceil(n / 8))
        for idx, (px, py) in enumerate(pts):
            is_hover = idx == self._hover_idx
            if is_hover:
                cr.set_line_width(1.0)
                cr.set_source_rgba(*accent, 0.35)
                cr.move_to(px, pad_t)
                cr.line_to(px, pad_t + plot_h)
                cr.stroke()

            r = 5.0 if is_hover else 3.5
            cr.arc(px, py, r, 0, math.tau)
            cr.set_source_rgba(*accent, 1.0)
            cr.fill()
            cr.arc(px, py, r * 0.45, 0, math.tau)
            cr.set_source_rgba(*pal["surface"], 1.0)
            cr.fill()

            if is_hover or n <= 7:
                vtxt = _format_num(items[idx].value, self._block.unit)
                vlbl = _pango_layout(cr, vtxt, size_pt=8.4, bold=is_hover, align=Pango.Alignment.CENTER)
                vw, vh = vlbl.get_pixel_size()
                cr.set_source_rgba(*pal["fg"], 0.95 if is_hover else 0.75)
                cr.move_to(max(4.0, min(width - vw - 4.0, px - vw / 2.0)), max(4.0, py - vh - 7.0))
                PangoCairo.show_layout(cr, vlbl)

            if idx % label_stride == 0 or idx == n - 1 or is_hover:
                xlbl = _pango_layout(cr, items[idx].label, size_pt=8.5, bold=is_hover, max_width=72, align=Pango.Alignment.CENTER)
                cr.set_source_rgba(*pal["muted"], 0.95)
                lx = max(38.0, min(width - 38.0, px))
                _show_centered_layout(cr, xlbl, lx, pad_t + plot_h + 8.0, box_width=72)


# --- Native Cairo Mermaid Flowchart & Sequence Diagram Card -----------------


class MermaidDiagramCard(Gtk.Box):
    """Native Cairo Mermaid diagram card with Diagram/Source crossfade."""

    def __init__(self, diagram: MermaidDiagram) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-diagram-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("helios-rich-header")

        icon = Gtk.Image.new_from_icon_name("network-workgroup-symbolic")
        icon.set_pixel_size(15)
        icon.add_css_class("dim-label")
        header.append(icon)

        title_lbl = Gtk.Label(label=diagram.title or "Diagram", xalign=0)
        title_lbl.add_css_class("caption-heading")
        title_lbl.set_ellipsize(3)
        title_lbl.set_hexpand(True)
        header.append(title_lbl)

        kind_lbl = Gtk.Label(
            label="Sequence" if diagram.kind == "sequence" else "Flowchart"
        )
        kind_lbl.add_css_class("caption")
        kind_lbl.add_css_class("dim-label")
        header.append(kind_lbl)

        toggle_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        toggle_box.add_css_class("linked")
        diag_btn = Gtk.ToggleButton(label="Diagram")
        diag_btn.add_css_class("flat")
        diag_btn.add_css_class("helios-segment-btn")
        src_btn = Gtk.ToggleButton(label="Source")
        src_btn.add_css_class("flat")
        src_btn.add_css_class("helios-segment-btn")
        src_btn.set_group(diag_btn)
        diag_btn.set_active(True)
        toggle_box.append(diag_btn)
        toggle_box.append(src_btn)
        header.append(toggle_box)

        copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        copy_btn.add_css_class("flat")
        copy_btn.add_css_class("circular")
        copy_btn.set_tooltip_text("Copy Mermaid source")
        copy_btn.connect("clicked", lambda btn: copy_text_with_feedback(btn, diagram.raw))
        header.append(copy_btn)
        self.append(header)

        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        stack.set_transition_duration(BASE_MS)
        stack.set_vhomogeneous(False)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroller.set_propagate_natural_height(True)
        # Keep the Python wrapper registered for theme changes while the
        # native scroller owns the canvas, just as ChartCard does.
        self._canvas = _MermaidCanvas(diagram)
        scroller.set_child(self._canvas)
        stack.add_named(scroller, "diagram")

        code = CodeBlock(diagram.raw, "mermaid")
        code.set_margin_top(0)
        code.set_margin_bottom(0)
        stack.add_named(code, "source")

        stack.set_visible_child_name("diagram")
        diag_btn.connect(
            "toggled",
            lambda b: stack.set_visible_child_name("diagram") if b.get_active() else None,
        )
        src_btn.connect(
            "toggled",
            lambda b: stack.set_visible_child_name("source") if b.get_active() else None,
        )
        self.append(stack)


class _MermaidCanvas(Gtk.DrawingArea):
    def __init__(self, diagram: MermaidDiagram) -> None:
        super().__init__()
        self._diagram = diagram
        self.set_hexpand(True)
        self._layout = self._compute_layout()
        req_w, req_h = self._layout["size"]
        self.set_content_width(max(320, req_w))
        self.set_content_height(max(110, req_h))
        self.set_draw_func(weak_callback(self, type(self)._on_draw))
        _subscribe_theme(self)

    def _compute_layout(self) -> dict:
        if self._diagram.kind == "sequence":
            return self._layout_sequence()
        return self._layout_flowchart()

    def _layout_sequence(self) -> dict:
        parts = self._diagram.participants
        msgs = self._diagram.messages
        col_gap = 152.0
        box_w = 122.0
        box_h = 34.0
        pad_x = 28.0
        pad_y = 20.0
        step_h = 44.0

        cols: dict[str, float] = {}
        for i, (pid, _label) in enumerate(parts):
            cols[pid] = pad_x + box_w / 2.0 + i * col_gap

        total_w = int(pad_x * 2 + max(1, len(parts) - 1) * col_gap + box_w)
        total_h = int(pad_y * 2 + box_h + 20 + len(msgs) * step_h + 18)
        return {
            "kind": "sequence",
            "cols": cols,
            "box_w": box_w,
            "box_h": box_h,
            "pad_y": pad_y,
            "step_h": step_h,
            "size": (total_w, total_h),
        }

    def _layout_flowchart(self) -> dict:
        nodes = self._diagram.nodes
        edges = self._diagram.edges
        horizontal = self._diagram.direction in {"LR", "RL"}
        reversed_dir = self._diagram.direction in {"RL", "BT"}

        indeg: dict[str, int] = {n.id: 0 for n in nodes}
        adj: dict[str, list[str]] = {n.id: [] for n in nodes}
        for e in edges:
            if e.src in adj and e.dst in indeg and e.src != e.dst:
                adj[e.src].append(e.dst)
                indeg[e.dst] += 1

        # Cycle-safe layered assignment
        layer: dict[str, int] = {}
        queue = [n.id for n in nodes if indeg[n.id] == 0]
        if not queue and nodes:
            queue = [nodes[0].id]
        for nid in queue:
            layer[nid] = 0

        head = 0
        max_steps = len(nodes) * max(2, len(edges) + 1)
        steps = 0
        while head < len(queue) and steps < max_steps:
            u = queue[head]
            head += 1
            steps += 1
            for v in adj.get(u, ()):
                cand = layer[u] + 1
                if v not in layer or (cand > layer[v] and cand < len(nodes)):
                    layer[v] = cand
                    queue.append(v)
        for n in nodes:
            layer.setdefault(n.id, 0)

        max_layer = max(layer.values()) if layer else 0
        if reversed_dir:
            layer = {nid: max_layer - lv for nid, lv in layer.items()}

        buckets: dict[int, list[MermaidNode]] = {}
        for n in nodes:
            buckets.setdefault(layer[n.id], []).append(n)

        node_sizes: dict[str, tuple[float, float]] = {}
        for n in nodes:
            lines = n.label.splitlines() or [n.label]
            longest = max(len(ln) for ln in lines)
            w = max(92.0, min(190.0, 28.0 + longest * 7.6))
            h = max(38.0, 18.0 + len(lines) * 16.0)
            if n.shape == "diamond":
                w = max(w + 26.0, 114.0)
                h = max(h + 18.0, 56.0)
            elif n.shape == "circle":
                d = max(56.0, min(96.0, max(w * 0.72, h + 16.0)))
                w = h = d
            node_sizes[n.id] = (w, h)

        pad = 24.0
        gap_main = 56.0
        gap_cross = 28.0
        positions: dict[str, tuple[float, float, float, float]] = {}

        if horizontal:
            x = pad
            max_y = pad
            for lv in sorted(buckets):
                group = buckets[lv]
                col_w = max(node_sizes[n.id][0] for n in group)
                col_h = sum(node_sizes[n.id][1] for n in group) + gap_cross * (len(group) - 1)
                max_y = max(max_y, pad + col_h)
                x += col_w + gap_main
            total_h = max(120.0, max_y + pad)
            x = pad
            for lv in sorted(buckets):
                group = buckets[lv]
                col_w = max(node_sizes[n.id][0] for n in group)
                col_h = sum(node_sizes[n.id][1] for n in group) + gap_cross * (len(group) - 1)
                y = (total_h - col_h) / 2.0
                for n in group:
                    nw, nh = node_sizes[n.id]
                    positions[n.id] = (x + (col_w - nw) / 2.0, y, nw, nh)
                    y += nh + gap_cross
                x += col_w + gap_main
            total_w = max(240.0, x - gap_main + pad)
        else:
            max_row_w = 0.0
            for lv in sorted(buckets):
                group = buckets[lv]
                row_w = sum(node_sizes[n.id][0] for n in group) + gap_cross * (len(group) - 1)
                max_row_w = max(max_row_w, row_w)
            total_w = max(280.0, max_row_w + pad * 2)
            y = pad
            for lv in sorted(buckets):
                group = buckets[lv]
                row_h = max(node_sizes[n.id][1] for n in group)
                row_w = sum(node_sizes[n.id][0] for n in group) + gap_cross * (len(group) - 1)
                x = (total_w - row_w) / 2.0
                for n in group:
                    nw, nh = node_sizes[n.id]
                    positions[n.id] = (x, y + (row_h - nh) / 2.0, nw, nh)
                    x += nw + gap_cross
                y += row_h + gap_main
            total_h = max(120.0, y - gap_main + pad)

        return {
            "kind": "flowchart",
            "horizontal": horizontal,
            "positions": positions,
            "size": (int(math.ceil(total_w)), int(math.ceil(total_h))),
        }

    def _on_draw(self, _area, cr: cairo.Context, width: int, height: int) -> None:
        pal = _palette()
        content_w, content_h = self._layout["size"]
        offset_x = max(0.0, (width - content_w) / 2.0)
        offset_y = max(0.0, (height - content_h) / 2.0)
        cr.save()
        cr.translate(offset_x, offset_y)
        if self._layout["kind"] == "sequence":
            self._draw_sequence(cr, pal)
        else:
            self._draw_flowchart(cr, pal)
        cr.restore()

    def _draw_arrowhead(
        self,
        cr: cairo.Context,
        tip_x: float,
        tip_y: float,
        angle: float,
        color: tuple[float, float, float],
        alpha: float = 0.9,
    ) -> None:
        size = 7.5
        cr.save()
        cr.translate(tip_x, tip_y)
        cr.rotate(angle)
        cr.move_to(0, 0)
        cr.line_to(-size, -size * 0.52)
        cr.line_to(-size * 0.78, 0)
        cr.line_to(-size, size * 0.52)
        cr.close_path()
        cr.set_source_rgba(*color, alpha)
        cr.fill()
        cr.restore()

    def _draw_flowchart(self, cr: cairo.Context, pal: dict) -> None:
        positions: dict[str, tuple[float, float, float, float]] = self._layout["positions"]
        horizontal: bool = self._layout["horizontal"]

        # 1. Draw edges behind nodes
        for edge in self._diagram.edges:
            if edge.src not in positions or edge.dst not in positions:
                continue
            sx, sy, sw, sh = positions[edge.src]
            dx, dy, dw, dh = positions[edge.dst]
            scx, scy = sx + sw / 2.0, sy + sh / 2.0
            dcx, dcy = dx + dw / 2.0, dy + dh / 2.0

            if horizontal:
                forward = dcx >= scx
                x1 = sx + sw if forward else sx
                y1 = scy
                x2 = dx if forward else dx + dw
                y2 = dcy
                ctrl = max(24.0, abs(x2 - x1) * 0.45)
                cx1, cy1 = (x1 + ctrl if forward else x1 - ctrl), y1
                cx2, cy2 = (x2 - ctrl if forward else x2 + ctrl), y2
            else:
                forward = dcy >= scy
                x1 = scx
                y1 = sy + sh if forward else sy
                x2 = dcx
                y2 = dy if forward else dy + dh
                ctrl = max(24.0, abs(y2 - y1) * 0.45)
                cx1, cy1 = x1, (y1 + ctrl if forward else y1 - ctrl)
                cx2, cy2 = x2, (y2 - ctrl if forward else y2 + ctrl)

            cr.save()
            if edge.style == "dotted":
                cr.set_dash([5.0, 4.0])
                cr.set_line_width(1.5)
                color = pal["muted"]
            elif edge.style == "thick":
                cr.set_line_width(2.6)
                color = pal["accent"]
            else:
                cr.set_line_width(1.6)
                color = pal["muted"]
            cr.set_source_rgba(*color, 0.85)
            cr.move_to(x1, y1)
            cr.curve_to(cx1, cy1, cx2, cy2, x2, y2)
            cr.stroke()
            cr.restore()

            if edge.style != "line":
                angle = math.atan2(y2 - cy2, x2 - cx2)
                self._draw_arrowhead(cr, x2, y2, angle, color, 0.9)

            if edge.label:
                mx = 0.125 * x1 + 0.375 * cx1 + 0.375 * cx2 + 0.125 * x2
                my = 0.125 * y1 + 0.375 * cy1 + 0.375 * cy2 + 0.125 * y2
                lbl = _pango_layout(cr, edge.label, size_pt=8.2, align=Pango.Alignment.CENTER)
                lw, lh = lbl.get_pixel_size()
                pw, ph = lw + 10.0, lh + 4.0
                _rounded_rect(cr, mx - pw / 2.0, my - ph / 2.0, pw, ph, 5.0)
                cr.set_source_rgba(*pal["surface"], 0.95)
                cr.fill_preserve()
                cr.set_line_width(1.0)
                cr.set_source_rgba(*pal["node_border"], 0.45)
                cr.stroke()
                cr.set_source_rgba(*pal["muted"], 0.96)
                cr.move_to(mx - lw / 2.0, my - lh / 2.0)
                PangoCairo.show_layout(cr, lbl)

        # 2. Draw nodes
        for idx, node in enumerate(self._diagram.nodes):
            if node.id not in positions:
                continue
            x, y, w, h = positions[node.id]
            accent_node = idx == 0 or node.shape == "diamond"
            border_rgb = pal["accent"] if accent_node else pal["node_border"]
            fill_alpha = 0.14 if accent_node else 1.0
            fill_rgb = pal["accent"] if accent_node else pal["node_bg"]

            if node.shape == "diamond":
                cr.new_path()
                cr.move_to(x + w / 2.0, y)
                cr.line_to(x + w, y + h / 2.0)
                cr.line_to(x + w / 2.0, y + h)
                cr.line_to(x, y + h / 2.0)
                cr.close_path()
            elif node.shape == "circle":
                cr.new_path()
                cr.arc(x + w / 2.0, y + h / 2.0, min(w, h) / 2.0, 0, math.tau)
            elif node.shape == "stadium":
                _rounded_rect(cr, x, y, w, h, h / 2.0)
            elif node.shape == "rounded":
                _rounded_rect(cr, x, y, w, h, 11.0)
            else:
                _rounded_rect(cr, x, y, w, h, 7.0)

            cr.set_source_rgba(*fill_rgb, fill_alpha)
            cr.fill_preserve()
            cr.set_line_width(1.4 if accent_node else 1.2)
            cr.set_source_rgba(*border_rgb, 0.82)
            cr.stroke()

            if node.shape == "cylinder":
                # Subtle top ellipse cap
                cr.save()
                cr.translate(x + w / 2.0, y + 6.0)
                cr.scale(w / 2.0 - 1.5, 4.5)
                cr.arc(0, 0, 1.0, 0, math.tau)
                cr.restore()
                cr.set_line_width(1.0)
                cr.set_source_rgba(*border_rgb, 0.55)
                cr.stroke()

            lbl_max_w = int(max(40, w - 16))
            lbl = _pango_layout(
                cr, node.label, size_pt=9.0, bold=accent_node,
                max_width=lbl_max_w, align=Pango.Alignment.CENTER,
            )
            _lw, lh = lbl.get_pixel_size()
            cr.set_source_rgba(*pal["fg"], 0.94)
            _show_centered_layout(cr, lbl, x + w / 2.0, y + (h - lh) / 2.0, box_width=lbl_max_w)

    def _draw_sequence(self, cr: cairo.Context, pal: dict) -> None:
        cols: dict[str, float] = self._layout["cols"]
        box_w: float = self._layout["box_w"]
        box_h: float = self._layout["box_h"]
        pad_y: float = self._layout["pad_y"]
        step_h: float = self._layout["step_h"]
        total_h = self._layout["size"][1]

        line_top = pad_y + box_h
        line_bot = total_h - 14.0

        # Lifelines + headers
        for pid, label in self._diagram.participants:
            cx = cols[pid]
            cr.save()
            cr.set_dash([4.0, 4.0])
            cr.set_line_width(1.1)
            cr.set_source_rgba(*pal["node_border"], 0.55)
            cr.move_to(cx, line_top)
            cr.line_to(cx, line_bot)
            cr.stroke()
            cr.restore()

            _rounded_rect(cr, cx - box_w / 2.0, pad_y, box_w, box_h, 8.0)
            cr.set_source_rgba(*pal["node_bg"], 1.0)
            cr.fill_preserve()
            cr.set_line_width(1.2)
            cr.set_source_rgba(*pal["accent"], 0.55)
            cr.stroke()

            hdr_max_w = int(box_w - 14)
            lbl = _pango_layout(
                cr, label, size_pt=9.0, bold=True,
                max_width=hdr_max_w, align=Pango.Alignment.CENTER,
            )
            _lw, lh = lbl.get_pixel_size()
            cr.set_source_rgba(*pal["fg"], 0.94)
            _show_centered_layout(cr, lbl, cx, pad_y + (box_h - lh) / 2.0, box_width=hdr_max_w)

        # Messages & notes
        y = line_top + 26.0
        for msg in self._diagram.messages:
            if msg.src not in cols or msg.dst not in cols:
                y += step_h
                continue
            x1 = cols[msg.src]
            x2 = cols[msg.dst]
            if msg.style == "note":
                lo, hi = min(x1, x2), max(x1, x2)
                nw = max(130.0, hi - lo + 70.0)
                nx = (lo + hi) / 2.0 - nw / 2.0
                _rounded_rect(cr, nx, y - 13.0, nw, 26.0, 7.0)
                cr.set_source_rgba(*pal["warning"], 0.14)
                cr.fill_preserve()
                cr.set_line_width(1.0)
                cr.set_source_rgba(*pal["warning"], 0.45)
                cr.stroke()
                note_max_w = int(nw - 14)
                nlbl = _pango_layout(cr, msg.label, size_pt=8.4, max_width=note_max_w, align=Pango.Alignment.CENTER)
                _lw, lh = nlbl.get_pixel_size()
                cr.set_source_rgba(*pal["fg"], 0.9)
                _show_centered_layout(cr, nlbl, nx + nw / 2.0, y - lh / 2.0, box_width=note_max_w)
            elif abs(x1 - x2) < 1.0:
                # Self-message loop
                cr.save()
                if msg.style == "dotted":
                    cr.set_dash([5.0, 4.0])
                cr.set_line_width(1.5)
                cr.set_source_rgba(*pal["accent"], 0.85)
                cr.move_to(x1, y - 4)
                cr.line_to(x1 + 36, y - 4)
                cr.line_to(x1 + 36, y + 12)
                cr.line_to(x1 + 2, y + 12)
                cr.stroke()
                cr.restore()
                self._draw_arrowhead(cr, x1 + 2, y + 12, math.pi, pal["accent"], 0.9)
                if msg.label:
                    mlbl = _pango_layout(cr, msg.label, size_pt=8.5, max_width=130)
                    cr.set_source_rgba(*pal["fg"], 0.88)
                    cr.move_to(x1 + 42, y - 6)
                    PangoCairo.show_layout(cr, mlbl)
            else:
                cr.save()
                if msg.style == "dotted":
                    cr.set_dash([5.0, 4.0])
                cr.set_line_width(1.6)
                color = pal["muted"] if msg.style == "dotted" else pal["accent"]
                cr.set_source_rgba(*color, 0.88)
                cr.move_to(x1, y)
                cr.line_to(x2, y)
                cr.stroke()
                cr.restore()
                angle = 0.0 if x2 > x1 else math.pi
                self._draw_arrowhead(cr, x2, y, angle, color, 0.92)
                if msg.label:
                    span = abs(x2 - x1)
                    msg_max_w = int(max(80, span - 14))
                    mlbl = _pango_layout(
                        cr, msg.label, size_pt=8.6,
                        max_width=msg_max_w, align=Pango.Alignment.CENTER,
                    )
                    _lw, lh = mlbl.get_pixel_size()
                    cr.set_source_rgba(*pal["fg"], 0.9)
                    _show_centered_layout(cr, mlbl, (x1 + x2) / 2.0, y - lh - 5.0, box_width=msg_max_w)
            y += step_h
