"""Inline images, responsive galleries, lightbox viewer, and SVG illustrations.

Renders local images and `````svg````` illustrations natively inside Helios chat
bubbles with Libadwaita styling, HiDPI scaling, smooth view transitions, and
one-click actions (Lightbox, Open in Browser Pane, Reveal in Files, Copy).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, GLib, Gtk  # noqa: E402

from helios.backend import browser_target, media  # noqa: E402
from helios.backend.rich_chat import (  # noqa: E402
    ImageGalleryBlock,
    ImageItem,
    SvgBlock,
    format_byte_size,
    resolve_local_image,
)
from helios.widgets._motion import BASE_MS  # noqa: E402
from helios.widgets.code_block import CodeBlock  # noqa: E402

SINGLE_MAX_W = 580
SINGLE_MAX_H = 360
TILE_MAX_W = 280
TILE_MAX_H = 190
SVG_MAX_W = 600
SVG_MAX_H = 380


def pixbuf_to_texture(pixbuf: GdkPixbuf.Pixbuf) -> Gdk.Texture:
    """Convert a GdkPixbuf into a Gdk.MemoryTexture without deprecated APIs."""
    fmt = (
        Gdk.MemoryFormat.R8G8B8A8
        if pixbuf.get_has_alpha()
        else Gdk.MemoryFormat.R8G8B8
    )
    return Gdk.MemoryTexture.new(
        pixbuf.get_width(),
        pixbuf.get_height(),
        fmt,
        pixbuf.read_pixel_bytes(),
        pixbuf.get_rowstride(),
    )


def load_scaled_image(
    path: Path, *, max_w: int, max_h: int
) -> tuple[Gdk.Texture, int, int, int, int] | None:
    """Load *path* into a scaled texture, returning ``(tex, disp_w, disp_h, nat_w, nat_h)``."""
    try:
        if path.suffix.lower() == ".svg":
            return load_svg_texture(path.read_bytes(), max_w=max_w, max_h=max_h)
        pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(path))
    except (GLib.Error, OSError, ValueError):
        return None
    if pixbuf is None:
        return None
    nat_w, nat_h = pixbuf.get_width(), pixbuf.get_height()
    if nat_w <= 0 or nat_h <= 0:
        return None
    scale = min(1.0, max_w / nat_w, max_h / nat_h)
    disp_w = max(1, round(nat_w * scale))
    disp_h = max(1, round(nat_h * scale))
    if scale < 1.0:
        # Render up to 2x display size so HiDPI screens stay sharp while keeping memory bounded.
        render_scale = min(1.0, scale * 2.0)
        scaled = pixbuf.scale_simple(
            max(1, round(nat_w * render_scale)),
            max(1, round(nat_h * render_scale)),
            GdkPixbuf.InterpType.BILINEAR,
        )
        if scaled is not None:
            pixbuf = scaled
    return pixbuf_to_texture(pixbuf), disp_w, disp_h, nat_w, nat_h


def load_full_texture(path: Path) -> Gdk.Texture | None:
    """Load the full-resolution texture for clipboard copy or lightbox zoom."""
    try:
        if path.suffix.lower() == ".svg":
            loaded = load_svg_texture(path.read_bytes(), max_w=1600, max_h=1200)
            return loaded[0] if loaded is not None else None
        return Gdk.Texture.new_from_filename(str(path))
    except (GLib.Error, OSError, ValueError):
        return None


def load_svg_texture(
    svg_bytes: bytes, *, max_w: int = SVG_MAX_W, max_h: int = SVG_MAX_H
) -> tuple[Gdk.Texture, int, int, int, int] | None:
    """Rasterize SVG bytes via GdkPixbuf/librsvg at crisp 2x resolution."""
    if not svg_bytes:
        return None
    try:
        probe = GdkPixbuf.PixbufLoader.new_with_type("svg")
        probe.write(svg_bytes)
        probe.close()
        base = probe.get_pixbuf()
    except (GLib.Error, ValueError):
        return None
    if base is None:
        return None
    nat_w = max(1, base.get_width())
    nat_h = max(1, base.get_height())
    scale = min(1.0, max_w / nat_w, max_h / nat_h)
    # Small icons/diagrams look better scaled gently up to a readable floor when tiny.
    if nat_w < 160 and nat_h < 120:
        scale = min(2.0, max_w / nat_w, max_h / nat_h)
    disp_w = max(1, round(nat_w * scale))
    disp_h = max(1, round(nat_h * scale))
    # Rasterize at 2x for crisp HiDPI edges.
    req_w = min(2048, max(disp_w * 2, nat_w))
    req_h = min(2048, max(disp_h * 2, nat_h))
    try:
        hi = GdkPixbuf.PixbufLoader.new_with_type("svg")
        hi.set_size(req_w, req_h)
        hi.write(svg_bytes)
        hi.close()
        hi_pb = hi.get_pixbuf()
        if hi_pb is not None:
            base = hi_pb
    except (GLib.Error, ValueError):
        pass
    return pixbuf_to_texture(base), disp_w, disp_h, nat_w, nat_h


def flash_copied(button: Gtk.Button, *, restore_icon: str = "edit-copy-symbolic") -> None:
    """Brief checkmark confirmation on a copy button, safely cancelling on destroy."""
    prev_timer = getattr(button, "_helios_copy_timer", 0)
    if prev_timer:
        try:
            GLib.source_remove(prev_timer)
        except Exception:
            pass
    button.set_icon_name("object-select-symbolic")
    button.add_css_class("helios-copy-confirmed")

    def _restore() -> bool:
        button._helios_copy_timer = 0  # type: ignore[attr-defined]
        button.set_icon_name(restore_icon)
        button.remove_css_class("helios-copy-confirmed")
        return False

    timer_id = GLib.timeout_add(1200, _restore)
    button._helios_copy_timer = timer_id  # type: ignore[attr-defined]
    if not getattr(button, "_helios_copy_cleanup_wired", False):
        def _cleanup(_w) -> None:
            tid = getattr(button, "_helios_copy_timer", 0)
            if tid:
                button._helios_copy_timer = 0  # type: ignore[attr-defined]
                try:
                    GLib.source_remove(tid)
                except Exception:
                    pass
        button.connect("destroy", _cleanup)
        button._helios_copy_cleanup_wired = True  # type: ignore[attr-defined]


def copy_text_with_feedback(button: Gtk.Button, text: str) -> None:
    display = Gdk.Display.get_default()
    if display is not None and text:
        display.get_clipboard().set(text)
        flash_copied(button)


def copy_texture_with_feedback(button: Gtk.Button, texture_fn: Callable[[], Gdk.Texture | None]) -> None:
    display = Gdk.Display.get_default()
    if display is None:
        return
    texture = texture_fn()
    if texture is not None:
        display.get_clipboard().set_texture(texture)
        flash_copied(button)


# --- Lightbox viewer --------------------------------------------------------


@dataclass(slots=True)
class LightboxItem:
    title: str
    subtitle: str
    texture_loader: Callable[[], Gdk.Texture | None]
    file_path: Path | None = None
    open_target: str = ""
    caption: str = ""


def present_media_lightbox(
    anchor: Gtk.Widget,
    items: list[LightboxItem],
    *,
    start_index: int = 0,
) -> Adw.Dialog | None:
    """Open an in-app Adw.Dialog media viewer with zoom and gallery navigation."""
    if not items:
        return None
    idx = max(0, min(start_index, len(items) - 1))
    state = {"index": idx, "zoom": 1.0, "fit": True, "texture": None}

    dialog = Adw.Dialog()
    dialog.set_content_width(940)
    dialog.set_content_height(700)
    dialog.set_can_close(True)

    toolbar_view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    title_widget = Adw.WindowTitle()
    header.set_title_widget(title_widget)

    prev_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
    prev_btn.set_tooltip_text("Previous image")
    prev_btn.add_css_class("flat")
    next_btn = Gtk.Button.new_from_icon_name("go-next-symbolic")
    next_btn.set_tooltip_text("Next image")
    next_btn.add_css_class("flat")
    if len(items) > 1:
        nav_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        nav_box.add_css_class("linked")
        nav_box.append(prev_btn)
        nav_box.append(next_btn)
        header.pack_start(nav_box)

    zoom_out_btn = Gtk.Button.new_from_icon_name("zoom-out-symbolic")
    zoom_out_btn.set_tooltip_text("Zoom out")
    zoom_out_btn.add_css_class("flat")
    fit_btn = Gtk.Button(label="Fit")
    fit_btn.set_tooltip_text("Toggle fit / 100%")
    fit_btn.add_css_class("flat")
    zoom_in_btn = Gtk.Button.new_from_icon_name("zoom-in-symbolic")
    zoom_in_btn.set_tooltip_text("Zoom in")
    zoom_in_btn.add_css_class("flat")

    copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
    copy_btn.set_tooltip_text("Copy image")
    copy_btn.add_css_class("flat")

    files_btn = Gtk.Button.new_from_icon_name("folder-open-symbolic")
    files_btn.set_tooltip_text("Reveal in Files")
    files_btn.add_css_class("flat")

    pane_btn = Gtk.Button.new_from_icon_name("web-browser-symbolic")
    pane_btn.set_tooltip_text("Open in Helios Browser")
    pane_btn.add_css_class("flat")

    right_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
    right_box.append(zoom_out_btn)
    right_box.append(fit_btn)
    right_box.append(zoom_in_btn)
    right_box.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
    right_box.append(copy_btn)
    right_box.append(files_btn)
    right_box.append(pane_btn)
    header.pack_end(right_box)
    toolbar_view.add_top_bar(header)

    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    scroller = Gtk.ScrolledWindow()
    scroller.set_hexpand(True)
    scroller.set_vexpand(True)
    scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

    picture = Gtk.Picture()
    picture.set_content_fit(Gtk.ContentFit.CONTAIN)
    picture.set_halign(Gtk.Align.CENTER)
    picture.set_valign(Gtk.Align.CENTER)
    picture.set_hexpand(True)
    picture.set_vexpand(True)
    picture.add_css_class("helios-lightbox-picture")
    scroller.set_child(picture)
    body.append(scroller)

    caption_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    caption_bar.add_css_class("helios-lightbox-caption")
    caption_lbl = Gtk.Label(xalign=0)
    caption_lbl.set_wrap(True)
    caption_lbl.set_hexpand(True)
    caption_lbl.add_css_class("caption")
    caption_lbl.add_css_class("dim-label")
    caption_bar.append(caption_lbl)
    body.append(caption_bar)

    toolbar_view.set_content(body)
    dialog.set_child(toolbar_view)

    def _apply_zoom() -> None:
        tex: Gdk.Texture | None = state["texture"]
        if tex is None:
            return
        if state["fit"]:
            picture.set_can_shrink(True)
            picture.set_size_request(-1, -1)
            fit_btn.set_label("Fit")
        else:
            z = state["zoom"]
            picture.set_can_shrink(False)
            picture.set_size_request(
                max(64, round(tex.get_width() * z)),
                max(64, round(tex.get_height() * z)),
            )
            fit_btn.set_label(f"{round(z * 100)}%")

    def _load_current() -> None:
        item = items[state["index"]]
        tex = item.texture_loader()
        state["texture"] = tex
        state["fit"] = True
        state["zoom"] = 1.0
        picture.set_paintable(tex)
        picture.set_alternative_text(item.caption or item.title)
        counter = f"{state['index'] + 1} of {len(items)}" if len(items) > 1 else ""
        sub_parts = [p for p in (counter, item.subtitle) if p]
        title_widget.set_title(item.title or "Image")
        title_widget.set_subtitle(" · ".join(sub_parts))
        caption_lbl.set_label(item.caption or "")
        caption_bar.set_visible(bool(item.caption))
        files_btn.set_visible(item.file_path is not None)
        pane_btn.set_visible(bool(item.open_target or item.file_path))
        prev_btn.set_sensitive(state["index"] > 0)
        next_btn.set_sensitive(state["index"] < len(items) - 1)
        _apply_zoom()

    def _step(delta: int) -> None:
        nxt = state["index"] + delta
        if 0 <= nxt < len(items):
            state["index"] = nxt
            _load_current()

    prev_btn.connect("clicked", lambda *_: _step(-1))
    next_btn.connect("clicked", lambda *_: _step(1))
    zoom_in_btn.connect(
        "clicked",
        lambda *_: (
            state.update(fit=False, zoom=min(4.0, (1.0 if state["fit"] else state["zoom"]) * 1.25)),
            _apply_zoom(),
        ),
    )
    zoom_out_btn.connect(
        "clicked",
        lambda *_: (
            state.update(fit=False, zoom=max(0.25, (1.0 if state["fit"] else state["zoom"]) / 1.25)),
            _apply_zoom(),
        ),
    )
    fit_btn.connect(
        "clicked",
        lambda *_: (state.update(fit=not state["fit"], zoom=1.0), _apply_zoom()),
    )
    copy_btn.connect(
        "clicked",
        lambda btn: copy_texture_with_feedback(btn, lambda: state["texture"]),
    )

    def _on_reveal(*_) -> None:
        item = items[state["index"]]
        if item.file_path is not None:
            anchor.activate_action("win.open-file-manager", GLib.Variant.new_string(str(item.file_path)))

    def _on_pane(*_) -> None:
        item = items[state["index"]]
        target = item.open_target or (str(item.file_path) if item.file_path else "")
        if target:
            anchor.activate_action("win.open-media", GLib.Variant.new_string(target))
            dialog.close()

    files_btn.connect("clicked", _on_reveal)
    pane_btn.connect("clicked", _on_pane)

    key_ctrl = Gtk.EventControllerKey()

    def _on_key(_ctrl, keyval: int, _keycode: int, _mod) -> bool:
        if keyval == Gdk.KEY_Left:
            _step(-1)
            return True
        if keyval == Gdk.KEY_Right:
            _step(1)
            return True
        if keyval in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
            state["fit"] = False
            state["zoom"] = min(4.0, state["zoom"] * 1.25)
            _apply_zoom()
            return True
        if keyval in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            state["fit"] = False
            state["zoom"] = max(0.25, state["zoom"] / 1.25)
            _apply_zoom()
            return True
        if keyval == Gdk.KEY_0:
            state["fit"] = True
            state["zoom"] = 1.0
            _apply_zoom()
            return True
        return False

    key_ctrl.connect("key-pressed", _on_key)
    dialog.add_controller(key_ctrl)

    _load_current()
    parent = anchor.get_root() or anchor
    dialog.present(parent)
    return dialog


# --- Inline Image & Gallery Widgets -----------------------------------------


def _image_meta_text(path: Path, nat_w: int, nat_h: int) -> str:
    parts = [f"{nat_w}×{nat_h}"]
    try:
        sz = path.stat().st_size
        if sz > 0:
            parts.append(format_byte_size(sz))
    except OSError:
        pass
    return " · ".join(parts)


def _fallback_image_link_card(item: ImageItem) -> Gtk.Widget:
    """Compact link card for remote or missing images (never fetches remote pixels)."""
    card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    card.add_css_class("helios-rich-card")
    card.add_css_class("helios-media-fallback")
    card.set_hexpand(True)

    is_remote = item.src.lower().startswith(("http://", "https://"))
    icon = Gtk.Image.new_from_icon_name(
        "image-x-generic-symbolic" if is_remote else "image-missing-symbolic"
    )
    icon.set_pixel_size(18)
    icon.add_css_class("dim-label")
    card.append(icon)

    text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    text_box.set_hexpand(True)
    title = Gtk.Label(label=item.caption or item.alt or "Image", xalign=0)
    title.add_css_class("heading")
    title.set_ellipsize(3)
    text_box.append(title)

    sub_text = item.src if is_remote else f"{item.src} · Not found on disk"
    sub = Gtk.Label(label=sub_text, xalign=0)
    sub.add_css_class("caption")
    sub.add_css_class("dim-label")
    sub.set_ellipsize(3)
    text_box.append(sub)
    card.append(text_box)

    if browser_target.is_preview_link(item.src) and is_remote:
        open_btn = Gtk.Button(label="Open in Browser")
        open_btn.add_css_class("flat")
        open_btn.add_css_class("helios-rich-action-btn")
        open_btn.set_valign(Gtk.Align.CENTER)
        open_btn.connect(
            "clicked",
            lambda btn, target=item.src: btn.activate_action(
                "win.open-media", GLib.Variant.new_string(target)
            ),
        )
        card.append(open_btn)
    return card


def build_image_gallery_widget(block: ImageGalleryBlock, *, cwd: str = "") -> Gtk.Widget:
    """Render one inline image card or a responsive multi-image gallery."""
    resolved_entries: list[tuple[ImageItem, Path | None]] = [
        (item, resolve_local_image(item.src, cwd)) for item in block.items
    ]
    if len(resolved_entries) == 1:
        item, path = resolved_entries[0]
        if path is None:
            return _fallback_image_link_card(item)
        return _SingleImageCard(item, path, title=block.title)
    return _ImageGalleryCard(resolved_entries, title=block.title)


class _SingleImageCard(Gtk.Box):
    """A full-width framed inline image inside a chat bubble."""

    def __init__(self, item: ImageItem, path: Path, *, title: str = "") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-media-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)
        self._path = path
        self._item = item

        loaded = load_scaled_image(path, max_w=SINGLE_MAX_W, max_h=SINGLE_MAX_H)
        if loaded is None:
            self.append(_fallback_image_link_card(item))
            return
        texture, disp_w, disp_h, nat_w, nat_h = loaded
        meta = _image_meta_text(path, nat_w, nat_h)
        caption = item.caption or item.alt or title or path.name

        lightbox_item = LightboxItem(
            title=title or path.name,
            subtitle=meta,
            texture_loader=lambda p=path: load_full_texture(p),
            file_path=path,
            open_target=str(path),
            caption=caption if caption != path.name else "",
        )

        # Stage button — click anywhere on the image to inspect in Lightbox.
        picture = Gtk.Picture.new_for_paintable(texture)
        picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        picture.set_can_shrink(True)
        picture.set_size_request(min(disp_w, SINGLE_MAX_W), min(disp_h, SINGLE_MAX_H))
        picture.set_halign(Gtk.Align.CENTER)
        picture.set_valign(Gtk.Align.CENTER)
        picture.set_alternative_text(caption)

        stage_btn = Gtk.Button(child=picture)
        stage_btn.add_css_class("flat")
        stage_btn.add_css_class("helios-media-stage")
        stage_btn.set_tooltip_text(f"{caption} ({meta}) — click to expand")
        stage_btn.connect(
            "clicked", lambda btn: present_media_lightbox(btn, [lightbox_item])
        )
        self.append(stage_btn)

        # Footer strip with caption, dimensions, and quick actions.
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        footer.add_css_class("helios-media-footer")

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        text_col.set_hexpand(True)
        cap_lbl = Gtk.Label(label=caption, xalign=0)
        cap_lbl.add_css_class("caption-heading")
        cap_lbl.set_ellipsize(3)
        text_col.append(cap_lbl)

        meta_lbl = Gtk.Label(label=meta, xalign=0)
        meta_lbl.add_css_class("caption")
        meta_lbl.add_css_class("dim-label")
        meta_lbl.add_css_class("helios-tabular")
        text_col.append(meta_lbl)
        footer.append(text_col)

        zoom_btn = Gtk.Button.new_from_icon_name("view-fullscreen-symbolic")
        zoom_btn.add_css_class("flat")
        zoom_btn.add_css_class("circular")
        zoom_btn.set_tooltip_text("Expand image")
        zoom_btn.connect(
            "clicked", lambda btn: present_media_lightbox(btn, [lightbox_item])
        )
        footer.append(zoom_btn)

        pane_btn = Gtk.Button.new_from_icon_name("web-browser-symbolic")
        pane_btn.add_css_class("flat")
        pane_btn.add_css_class("circular")
        pane_btn.set_tooltip_text("Open in Helios Browser")
        pane_btn.connect(
            "clicked",
            lambda btn, p=str(path): btn.activate_action(
                "win.open-media", GLib.Variant.new_string(p)
            ),
        )
        footer.append(pane_btn)

        files_btn = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        files_btn.add_css_class("flat")
        files_btn.add_css_class("circular")
        files_btn.set_tooltip_text("Reveal in Files")
        files_btn.connect(
            "clicked",
            lambda btn, p=str(path): btn.activate_action(
                "win.open-file-manager", GLib.Variant.new_string(p)
            ),
        )
        footer.append(files_btn)

        copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        copy_btn.add_css_class("flat")
        copy_btn.add_css_class("circular")
        copy_btn.set_tooltip_text("Copy image")
        copy_btn.connect(
            "clicked",
            lambda btn, p=path: copy_texture_with_feedback(btn, lambda: load_full_texture(p)),
        )
        footer.append(copy_btn)

        self.append(footer)


class _ImageGalleryCard(Gtk.Box):
    """A wrapping multi-image showcase with shared Lightbox navigation."""

    def __init__(
        self,
        entries: list[tuple[ImageItem, Path | None]],
        *,
        title: str = "",
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-gallery-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("helios-rich-header")
        icon = Gtk.Image.new_from_icon_name("image-x-generic-symbolic")
        icon.set_pixel_size(15)
        icon.add_css_class("dim-label")
        header.append(icon)

        heading = Gtk.Label(label=title or "Gallery", xalign=0)
        heading.add_css_class("caption-heading")
        heading.set_hexpand(True)
        header.append(heading)

        count_chip = Gtk.Label(label=f"{len(entries)} images")
        count_chip.add_css_class("caption")
        count_chip.add_css_class("helios-chip")
        header.append(count_chip)
        self.append(header)

        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_homogeneous(True)
        flow.set_min_children_per_line(1)
        flow.set_max_children_per_line(3)
        flow.set_column_spacing(8)
        flow.set_row_spacing(8)
        flow.set_margin_start(10)
        flow.set_margin_end(10)
        flow.set_margin_top(10)
        flow.set_margin_bottom(10)

        lightbox_items: list[LightboxItem] = []
        lightbox_index_by_entry: dict[int, int] = {}

        for idx, (item, path) in enumerate(entries):
            if path is not None:
                loaded = load_scaled_image(path, max_w=TILE_MAX_W, max_h=TILE_MAX_H)
                if loaded is not None:
                    tex, disp_w, disp_h, nat_w, nat_h = loaded
                    meta = _image_meta_text(path, nat_w, nat_h)
                    caption = item.caption or item.alt or path.name
                    lb_idx = len(lightbox_items)
                    lightbox_index_by_entry[idx] = lb_idx
                    lightbox_items.append(
                        LightboxItem(
                            title=path.name,
                            subtitle=meta,
                            texture_loader=lambda p=path: load_full_texture(p),
                            file_path=path,
                            open_target=str(path),
                            caption=caption if caption != path.name else "",
                        )
                    )
                    tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                    tile.add_css_class("helios-gallery-tile")
                    pic = Gtk.Picture.new_for_paintable(tex)
                    pic.set_content_fit(Gtk.ContentFit.CONTAIN)
                    pic.set_can_shrink(True)
                    pic.set_size_request(min(disp_w, TILE_MAX_W), min(disp_h, TILE_MAX_H))
                    pic.set_alternative_text(caption)
                    btn = Gtk.Button(child=pic)
                    btn.add_css_class("flat")
                    btn.add_css_class("helios-media-stage")
                    btn.set_tooltip_text(f"{caption} ({meta}) — click to inspect")
                    btn.connect(
                        "clicked",
                        lambda b, start=lb_idx: present_media_lightbox(
                            b, lightbox_items, start_index=start
                        ),
                    )
                    tile.append(btn)

                    cap_lbl = Gtk.Label(label=caption, xalign=0)
                    cap_lbl.add_css_class("caption")
                    cap_lbl.set_ellipsize(3)
                    cap_lbl.set_margin_start(6)
                    cap_lbl.set_margin_end(6)
                    cap_lbl.set_margin_bottom(6)
                    tile.append(cap_lbl)
                    flow.append(tile)
                    continue
            flow.append(_fallback_image_link_card(item))

        self.append(flow)


# --- SVG Vector Illustration Card -------------------------------------------


class SvgIllustrationCard(Gtk.Box):
    """Inline SVG illustration with Preview/Source crossfade and canvas tone toggle."""

    _CANVAS_MODES = ("auto", "light", "dark")

    def __init__(self, block: SvgBlock) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-svg-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)
        self._block = block
        self._canvas_index = 0

        loaded = load_svg_texture(block.svg.encode("utf-8"))

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("helios-rich-header")

        icon = Gtk.Image.new_from_icon_name("applications-graphics-symbolic")
        icon.set_pixel_size(15)
        icon.add_css_class("dim-label")
        header.append(icon)

        title_lbl = Gtk.Label(label=block.title or "Illustration", xalign=0)
        title_lbl.add_css_class("caption-heading")
        title_lbl.set_ellipsize(3)
        title_lbl.set_hexpand(True)
        header.append(title_lbl)

        if loaded is not None:
            _tex, _dw, _dh, nat_w, nat_h = loaded
            dim_chip = Gtk.Label(label=f"SVG · {nat_w}×{nat_h}")
            dim_chip.add_css_class("caption")
            dim_chip.add_css_class("dim-label")
            dim_chip.add_css_class("helios-tabular")
            header.append(dim_chip)

        # Preview / Source toggle pill.
        toggle_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        toggle_box.add_css_class("linked")
        preview_btn = Gtk.ToggleButton(label="Preview")
        preview_btn.add_css_class("flat")
        preview_btn.add_css_class("helios-segment-btn")
        source_btn = Gtk.ToggleButton(label="Source")
        source_btn.add_css_class("flat")
        source_btn.add_css_class("helios-segment-btn")
        source_btn.set_group(preview_btn)
        toggle_box.append(preview_btn)
        toggle_box.append(source_btn)
        header.append(toggle_box)

        canvas_btn = Gtk.Button.new_from_icon_name("display-brightness-symbolic")
        canvas_btn.add_css_class("flat")
        canvas_btn.add_css_class("circular")
        canvas_btn.set_tooltip_text("Switch illustration background (Auto / Light / Dark)")
        header.append(canvas_btn)

        if loaded is not None:
            zoom_btn = Gtk.Button.new_from_icon_name("view-fullscreen-symbolic")
            zoom_btn.add_css_class("flat")
            zoom_btn.add_css_class("circular")
            zoom_btn.set_tooltip_text("Expand illustration")
            zoom_btn.connect("clicked", self._on_expand)
            header.append(zoom_btn)

        pane_btn = Gtk.Button.new_from_icon_name("web-browser-symbolic")
        pane_btn.add_css_class("flat")
        pane_btn.add_css_class("circular")
        pane_btn.set_tooltip_text("Open SVG in Helios Browser")
        pane_btn.connect("clicked", self._on_open_in_pane)
        header.append(pane_btn)

        copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        copy_btn.add_css_class("flat")
        copy_btn.add_css_class("circular")
        copy_btn.set_tooltip_text("Copy SVG source")
        copy_btn.connect("clicked", lambda btn: copy_text_with_feedback(btn, block.svg))
        header.append(copy_btn)
        self.append(header)

        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        stack.set_transition_duration(BASE_MS)
        stack.set_vhomogeneous(False)
        self._stack = stack

        stage_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        stage_wrap.add_css_class("helios-svg-canvas")
        stage_wrap.add_css_class("helios-svg-canvas-auto")
        self._stage_wrap = stage_wrap

        if loaded is not None:
            tex, disp_w, disp_h, _nw, _nh = loaded
            pic = Gtk.Picture.new_for_paintable(tex)
            pic.set_content_fit(Gtk.ContentFit.CONTAIN)
            pic.set_can_shrink(True)
            pic.set_size_request(min(disp_w, SVG_MAX_W), min(disp_h, SVG_MAX_H))
            pic.set_halign(Gtk.Align.CENTER)
            pic.set_valign(Gtk.Align.CENTER)
            pic.set_alternative_text(block.title or "SVG illustration")
            stage_btn = Gtk.Button(child=pic)
            stage_btn.add_css_class("flat")
            stage_btn.add_css_class("helios-media-stage")
            stage_btn.connect("clicked", self._on_expand)
            stage_wrap.append(stage_btn)
        else:
            err = Gtk.Label(label="Could not rasterize SVG preview; showing source.", xalign=0)
            err.add_css_class("caption")
            err.add_css_class("dim-label")
            err.set_margin_start(12)
            err.set_margin_top(10)
            err.set_margin_bottom(10)
            stage_wrap.append(err)

        stack.add_named(stage_wrap, "preview")

        source_code = CodeBlock(block.svg, "xml")
        source_code.set_margin_top(0)
        source_code.set_margin_bottom(0)
        stack.add_named(source_code, "source")

        if loaded is not None:
            preview_btn.set_active(True)
            stack.set_visible_child_name("preview")
        else:
            source_btn.set_active(True)
            stack.set_visible_child_name("source")
            canvas_btn.set_visible(False)

        preview_btn.connect(
            "toggled",
            lambda b: (stack.set_visible_child_name("preview"), canvas_btn.set_visible(True))
            if b.get_active()
            else None,
        )
        source_btn.connect(
            "toggled",
            lambda b: (stack.set_visible_child_name("source"), canvas_btn.set_visible(False))
            if b.get_active()
            else None,
        )
        canvas_btn.connect("clicked", self._on_cycle_canvas)
        self.append(stack)

    def _on_cycle_canvas(self, _btn: Gtk.Button) -> None:
        old = self._CANVAS_MODES[self._canvas_index]
        self._stage_wrap.remove_css_class(f"helios-svg-canvas-{old}")
        self._canvas_index = (self._canvas_index + 1) % len(self._CANVAS_MODES)
        new = self._CANVAS_MODES[self._canvas_index]
        self._stage_wrap.add_css_class(f"helios-svg-canvas-{new}")

    def _on_expand(self, btn: Gtk.Widget) -> None:
        svg_bytes = self._block.svg.encode("utf-8")
        cached = media.cached_document_path(self._block.svg, suffix=".svg")
        lb = LightboxItem(
            title=self._block.title or "Illustration",
            subtitle="SVG vector illustration",
            texture_loader=lambda: (
                res[0] if (res := load_svg_texture(svg_bytes, max_w=1600, max_h=1200)) else None
            ),
            file_path=cached,
            open_target=str(cached) if cached else "",
        )
        present_media_lightbox(btn, [lb])

    def _on_open_in_pane(self, btn: Gtk.Widget) -> None:
        cached = media.cached_document_path(self._block.svg, suffix=".svg")
        if cached is not None:
            btn.activate_action("win.open-media", GLib.Variant.new_string(str(cached)))
