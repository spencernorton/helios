"""Interactive rich chat cards: browser prompts, file links, callouts, disclosures,
metrics, steps, tabs, actions, sandboxed HTML previews, and extensible rich cards.

All cards inherit Libadwaita system colors and Helios motion tokens
(``FAST_MS`` / ``BASE_MS``), stay keyboard-accessible, and lazily allocate any
embedded WebKit preview only on explicit user click.
"""

from __future__ import annotations

import json
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from helios.backend import browser_target, media, playtest  # noqa: E402
from helios.backend.rich_chat import (  # noqa: E402
    CALLOUT_KINDS,
    ActionItem,
    ActionsBlock,
    BrowserPromptBlock,
    CalloutBlock,
    DetailsBlock,
    FilesBlock,
    HtmlPreviewBlock,
    MetricsBlock,
    PlaytestBlock,
    RichCardBlock,
    StepsBlock,
    TabsBlock,
    build_sandboxed_html_document,
    inspect_file_item,
    resolve_local_image,
)
from helios.widgets._clipboard import copy_text_with_feedback, flash_copied  # noqa: E402
from helios.widgets._signals import weak_callback  # noqa: E402
from helios.widgets._motion import BASE_MS, FAST_MS  # noqa: E402
from helios.widgets.code_block import CodeBlock  # noqa: E402
from helios.widgets.rich_media import (  # noqa: E402
    LightboxItem,
    load_full_texture,
    load_scaled_image,
    present_media_lightbox,
)

BodyRenderer = Callable[[str], Gtk.Widget]


def _load_webkit():
    try:
        gi.require_version("WebKit", "6.0")
        from gi.repository import WebKit
    except (ImportError, ValueError):
        return None
    return WebKit


def _action_icon(action: ActionItem) -> str:
    if action.icon:
        return action.icon
    return {
        "browser": "web-browser-symbolic",
        "external": "window-new-symbolic",
        "files": "folder-open-symbolic",
        "copy": "edit-copy-symbolic",
        "composer": "mail-reply-sender-symbolic",
    }.get(action.kind, "go-next-symbolic")


def _build_action_button(action: ActionItem) -> Gtk.Button:
    btn = Gtk.Button()
    content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    icon = Gtk.Image.new_from_icon_name(_action_icon(action))
    icon.set_pixel_size(14)
    content.append(icon)
    lbl = Gtk.Label(label=action.label)
    content.append(lbl)
    btn.set_child(content)
    btn.add_css_class("helios-rich-action-btn")
    if action.style == "primary":
        btn.add_css_class("suggested-action")
    elif action.style == "destructive":
        btn.add_css_class("destructive-action")

    if action.kind == "browser":
        btn.set_tooltip_text(f"Open in Helios Browser: {action.target}")
        btn.connect(
            "clicked",
            lambda b, t=action.target: b.activate_action(
                "win.open-media", GLib.Variant.new_string(t)
            ),
        )
    elif action.kind == "external":
        btn.set_tooltip_text(f"Open in external app: {action.target}")
        btn.connect(
            "clicked",
            lambda b, t=action.target: b.activate_action(
                "win.open-external", GLib.Variant.new_string(t)
            ),
        )
    elif action.kind == "files":
        btn.set_tooltip_text(f"Open in Files: {action.target}")
        btn.connect(
            "clicked",
            lambda b, t=action.target: b.activate_action(
                "win.open-file-manager", GLib.Variant.new_string(t)
            ),
        )
    elif action.kind == "copy":
        btn.set_tooltip_text("Copy to clipboard")
        btn.connect(
            "clicked",
            lambda b: copy_text_with_feedback(
                b, action.target, icon=icon, restore_icon=_action_icon(action)
            ),
        )
    elif action.kind == "composer":
        btn.set_tooltip_text("Insert prompt into composer")
        btn.connect(
            "clicked",
            lambda b, t=action.target: b.activate_action(
                "win.prefill-composer", GLib.Variant.new_string(t)
            ),
        )
    return btn


def _action_flow(actions: list[ActionItem]) -> Gtk.FlowBox:
    flow = Gtk.FlowBox()
    flow.set_selection_mode(Gtk.SelectionMode.NONE)
    flow.set_homogeneous(False)
    flow.set_max_children_per_line(6)
    flow.set_column_spacing(8)
    flow.set_row_spacing(6)
    flow.add_css_class("helios-rich-actions-row")
    for action in actions:
        flow.append(_build_action_button(action))
    return flow


# --- Callout / Alert Card ---------------------------------------------------


class CalloutCard(Gtk.Box):
    """GitHub-style callout (Note, Tip, Important, Warning, Caution, Success)."""

    def __init__(self, block: CalloutBlock, render_body: BodyRenderer) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("helios-callout")
        self.add_css_class(f"helios-callout-{block.kind}")
        self.set_hexpand(True)

        default_title, icon_name = CALLOUT_KINDS.get(
            block.kind, ("Note", "dialog-information-symbolic")
        )
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(15)
        icon.add_css_class("helios-callout-icon")
        head.append(icon)

        title = Gtk.Label(label=block.title or default_title, xalign=0)
        title.add_css_class("caption-heading")
        title.add_css_class("helios-callout-title")
        title.set_wrap(True)
        title.set_hexpand(True)
        head.append(title)
        self.append(head)

        if block.body:
            self.append(render_body(block.body))


# --- Smooth Collapsible Disclosure (<details>) ------------------------------


class DisclosureCard(Gtk.Box):
    """Native Gtk.Revealer disclosure card for Markdown ``<details>`` blocks."""

    def __init__(self, block: DetailsBlock, render_body: BodyRenderer) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-disclosure")
        self.set_hexpand(True)
        self._block = block
        self._render_body = render_body
        self._built = False

        toggle = Gtk.ToggleButton()
        toggle.add_css_class("flat")
        toggle.add_css_class("helios-disclosure-toggle")
        toggle.set_hexpand(True)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._chevron = Gtk.Image.new_from_icon_name("pan-end-symbolic")
        self._chevron.set_pixel_size(14)
        self._chevron.add_css_class("dim-label")
        row.append(self._chevron)

        summary = Gtk.Label(label=block.summary or "Details", xalign=0)
        summary.add_css_class("caption-heading")
        summary.set_wrap(True)
        summary.set_hexpand(True)
        row.append(summary)
        toggle.set_child(row)
        self.append(toggle)

        self._revealer = Gtk.Revealer()
        self._revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self._revealer.set_transition_duration(BASE_MS)
        self._body_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._body_wrap.add_css_class("helios-disclosure-body")
        self._revealer.set_child(self._body_wrap)
        self.append(self._revealer)

        toggle.connect("toggled", weak_callback(self, type(self)._on_toggled))
        if block.open_default:
            toggle.set_active(True)

    def _on_toggled(self, btn: Gtk.ToggleButton) -> None:
        opened = btn.get_active()
        self._chevron.set_from_icon_name(
            "pan-down-symbolic" if opened else "pan-end-symbolic"
        )
        if opened and not self._built:
            self._built = True
            if self._block.body:
                self._body_wrap.append(self._render_body(self._block.body))
        self._revealer.set_reveal_child(opened)


# --- Browser Open Prompt Window ---------------------------------------------


class BrowserPromptCard(Gtk.Box):
    """In-chat browser prompt window with Helios Browser, External Browser,
    Show in Files, Copy URL, and lazy sandboxed Inline Preview drawer."""

    def __init__(self, block: BrowserPromptBlock, *, cwd: str = "") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-browser-prompt")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)
        self._block = block
        self._cwd = cwd
        self._webview = None
        self._preview_loaded = False

        # Mini window header
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("helios-rich-header")
        header.add_css_class("helios-browser-prompt-header")

        icon_name = {
            "local": "text-html-symbolic",
            "localhost": "network-server-symbolic",
            "web": "web-browser-symbolic",
        }.get(block.scope_kind, "web-browser-symbolic")
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(16)
        icon.add_css_class("helios-browser-prompt-icon")
        header.append(icon)

        title_lbl = Gtk.Label(label=block.title or "Open in Browser", xalign=0)
        title_lbl.add_css_class("heading")
        title_lbl.set_ellipsize(3)
        title_lbl.set_hexpand(True)
        header.append(title_lbl)

        scope_text = {
            "local": "Local file",
            "localhost": "Localhost",
            "web": "Web",
        }.get(block.scope_kind, "Link")
        scope_chip = Gtk.Label(label=scope_text)
        scope_chip.add_css_class("caption")
        scope_chip.add_css_class("helios-chip")
        header.append(scope_chip)

        copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        copy_btn.add_css_class("flat")
        copy_btn.add_css_class("circular")
        copy_btn.set_tooltip_text("Copy address")
        copy_btn.connect("clicked", lambda btn: copy_text_with_feedback(btn, block.url))
        header.append(copy_btn)
        self.append(header)

        # Body: address bar pill, optional description, optional thumbnail
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.add_css_class("helios-browser-prompt-body")

        addr_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        addr_box.add_css_class("helios-browser-url-bar")
        addr_icon_name = (
            "channel-secure-symbolic"
            if block.url.lower().startswith("https://")
            else ("folder-documents-symbolic" if block.scope_kind == "local" else "globe-symbolic")
        )
        addr_icon = Gtk.Image.new_from_icon_name(addr_icon_name)
        addr_icon.set_pixel_size(13)
        addr_icon.add_css_class("dim-label")
        addr_box.append(addr_icon)

        addr_lbl = Gtk.Label(label=block.display_url or block.url, xalign=0)
        addr_lbl.add_css_class("caption")
        addr_lbl.add_css_class("monospace")
        addr_lbl.add_css_class("dim-label")
        addr_lbl.set_ellipsize(3)
        addr_lbl.set_hexpand(True)
        addr_lbl.set_tooltip_text(block.url)
        addr_box.append(addr_lbl)
        body.append(addr_box)

        if block.description:
            desc = Gtk.Label(label=block.description, xalign=0)
            desc.set_wrap(True)
            desc.set_wrap_mode(2)
            desc.add_css_class("dim-label")
            body.append(desc)

        if block.preview_image:
            img_path = resolve_local_image(block.preview_image, cwd)
            if img_path is not None:
                loaded = load_scaled_image(img_path, max_w=520, max_h=200)
                if loaded is not None:
                    tex, dw, dh, _nw, _nh = loaded
                    pic = Gtk.Picture.new_for_paintable(tex)
                    pic.set_content_fit(Gtk.ContentFit.CONTAIN)
                    pic.set_can_shrink(True)
                    pic.set_size_request(min(dw, 520), min(dh, 200))
                    pic.add_css_class("helios-browser-thumb")
                    body.append(pic)

        # Action row — wraps cleanly on narrow viewports
        actions_box = Gtk.FlowBox()
        actions_box.set_selection_mode(Gtk.SelectionMode.NONE)
        actions_box.set_homogeneous(False)
        actions_box.set_max_children_per_line(6)
        actions_box.set_column_spacing(8)
        actions_box.set_row_spacing(6)
        actions_box.add_css_class("helios-rich-actions-row")

        open_pane_btn = _build_action_button(
            ActionItem(
                label=block.open_label or "Open in Helios Browser",
                kind="browser",
                target=block.url,
                style="primary",
                icon="web-browser-symbolic",
            )
        )
        actions_box.append(open_pane_btn)

        open_ext_btn = _build_action_button(
            ActionItem(
                label=block.external_label or "Open in External Browser",
                kind="external",
                target=block.url,
                style="secondary",
                icon="window-new-symbolic",
            )
        )
        actions_box.append(open_ext_btn)

        if block.scope_kind == "local":
            reveal_btn = _build_action_button(
                ActionItem(
                    label="Show in Files",
                    kind="files",
                    target=block.url,
                    style="secondary",
                    icon="folder-open-symbolic",
                )
            )
            actions_box.append(reveal_btn)

        webkit_avail = _load_webkit() is not None
        self._preview_revealer = Gtk.Revealer()
        self._preview_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self._preview_revealer.set_transition_duration(BASE_MS)
        self._preview_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._preview_slot.add_css_class("helios-inline-preview-frame")
        self._preview_revealer.set_child(self._preview_slot)

        if webkit_avail and block.scope_kind != "invalid":
            preview_toggle = Gtk.ToggleButton()
            pt_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            pt_box.append(Gtk.Image.new_from_icon_name("view-reveal-symbolic"))
            pt_box.append(Gtk.Label(label="Preview Inline"))
            preview_toggle.set_child(pt_box)
            preview_toggle.add_css_class("flat")
            preview_toggle.add_css_class("helios-rich-action-btn")
            preview_toggle.set_tooltip_text("Expand an inline browser preview inside chat")
            preview_toggle.connect("toggled", weak_callback(self, type(self)._on_preview_toggled))
            actions_box.append(preview_toggle)
            self._preview_toggle = preview_toggle
        else:
            self._preview_toggle = None

        body.append(actions_box)
        self.append(body)
        self.append(self._preview_revealer)

    def _on_preview_toggled(self, btn: Gtk.ToggleButton) -> None:
        show = btn.get_active()
        if show and not self._preview_loaded:
            self._populate_inline_preview()
        elif not show:
            self._teardown_webview()
        self._preview_revealer.set_reveal_child(show)

    def _clear_preview_slot(self) -> None:
        while (child := self._preview_slot.get_first_child()) is not None:
            self._preview_slot.remove(child)

    def _populate_inline_preview(self) -> None:
        self._clear_preview_slot()
        self._preview_loaded = True
        try:
            resolved = browser_target.resolve(self._block.url, self._cwd)
        except browser_target.TargetError as exc:
            lbl = Gtk.Label(label=str(exc), xalign=0)
            lbl.add_css_class("caption")
            lbl.add_css_class("dim-label")
            self._preview_slot.append(lbl)
            return

        # External websites require explicit one-click confirmation before loading inline.
        scope = browser_target.consent_scope(resolved, self._cwd)
        if scope and self._block.scope_kind == "web":
            gate = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            gate.add_css_class("helios-inline-preview-gate")
            msg = Gtk.Label(
                label=f"Load external page {scope} inside chat?",
                xalign=0,
            )
            msg.set_wrap(True)
            msg.set_hexpand(True)
            msg.add_css_class("caption")
            gate.append(msg)
            load_btn = Gtk.Button(label="Load Preview")
            load_btn.add_css_class("suggested-action")
            load_btn.connect("clicked", weak_callback(self, lambda owner, *_: owner._mount_webview(resolved)))
            gate.append(load_btn)
            self._preview_slot.append(gate)
            return

        self._mount_webview(resolved)

    def _mount_webview(self, resolved_url: str) -> None:
        self._teardown_webview()
        self._clear_preview_slot()
        WebKit = _load_webkit()
        if WebKit is None:
            return
        view = WebKit.WebView()
        view.set_hexpand(True)
        view.set_size_request(-1, 340)
        settings = view.get_settings()
        if settings is not None:
            settings.set_enable_javascript(True)
            settings.set_enable_developer_extras(False)
        if resolved_url.startswith("file://"):
            # Render local HTML content safely via load_html or direct local file
            # (never exposing parent directories through unrestricted file://).
            local = browser_target.resolve_local_file_or_dir(resolved_url, self._cwd)
            if local is not None and not local[1]:
                path_str = local[0]
                if path_str.lower().endswith((".html", ".htm", ".xhtml", ".svg")):
                    try:
                        raw = open(path_str, encoding="utf-8", errors="replace").read(262_144)
                        dark = bool(Adw.StyleManager.get_default().get_dark())
                        view.load_html(build_sandboxed_html_document(raw, dark=dark), "about:blank")
                    except OSError:
                        view.load_uri("about:blank")
                else:
                    view.load_uri(resolved_url)
            else:
                view.load_uri("about:blank")
        else:
            view.load_uri(resolved_url)
        self._webview = view
        self._preview_slot.append(view)

    def _teardown_webview(self) -> None:
        if self._webview is not None:
            try:
                self._webview.stop_loading()
                if hasattr(self._webview, "terminate_web_process"):
                    self._webview.terminate_web_process()
            except Exception:
                pass
            self._webview = None
        self._preview_loaded = False
        self._clear_preview_slot()

    def shutdown(self) -> None:
        self._teardown_webview()


# --- File Browser Open Links Card -------------------------------------------


class FilesCard(Gtk.Box):
    """Workspace file & folder card with live disk metadata and Reveal-in-Files actions."""

    def __init__(self, block: FilesBlock, *, cwd: str = "") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-files-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)

        infos = [inspect_file_item(it, cwd) for it in block.items]
        default_title = (
            "Folder" if len(infos) == 1 and infos[0].is_dir
            else ("File" if len(infos) == 1 else "Files")
        )

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("helios-rich-header")
        hicon = Gtk.Image.new_from_icon_name("folder-open-symbolic")
        hicon.set_pixel_size(15)
        hicon.add_css_class("dim-label")
        header.append(hicon)

        htitle = Gtk.Label(label=block.title or default_title, xalign=0)
        htitle.add_css_class("caption-heading")
        htitle.set_hexpand(True)
        header.append(htitle)

        if len(infos) > 1:
            chip = Gtk.Label(label=f"{len(infos)} items")
            chip.add_css_class("caption")
            chip.add_css_class("helios-chip")
            header.append(chip)
        self.append(header)

        if block.description:
            desc = Gtk.Label(label=block.description, xalign=0)
            desc.set_wrap(True)
            desc.add_css_class("caption")
            desc.add_css_class("dim-label")
            desc.set_margin_start(12)
            desc.set_margin_end(12)
            desc.set_margin_top(8)
            self.append(desc)

        rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        for idx, info in enumerate(infos):
            if idx > 0:
                rows_box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
            rows_box.append(self._build_row(info))
        self.append(rows_box)

    def _build_row(self, info) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.add_css_class("helios-file-row")
        if not info.exists:
            row.add_css_class("helios-file-missing")

        plate = Gtk.CenterBox()
        plate.add_css_class("helios-file-icon-plate")
        plate.set_hexpand(False)
        plate.set_vexpand(False)
        plate.set_valign(Gtk.Align.CENTER)
        plate.set_halign(Gtk.Align.START)
        plate.set_size_request(36, 36)
        icon = Gtk.Image.new_from_icon_name(info.icon_name)
        icon.set_pixel_size(18)
        icon.set_halign(Gtk.Align.CENTER)
        icon.set_valign(Gtk.Align.CENTER)
        plate.set_center_widget(icon)
        row.append(plate)

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_col.set_hexpand(True)
        text_col.set_valign(Gtk.Align.CENTER)

        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        name_lbl = Gtk.Label(label=info.label, xalign=0)
        name_lbl.add_css_class("heading")
        name_lbl.set_ellipsize(3)
        name_row.append(name_lbl)

        meta_lbl = Gtk.Label(label=info.meta_label, xalign=0)
        meta_lbl.add_css_class("caption")
        meta_lbl.add_css_class("dim-label")
        meta_lbl.add_css_class("helios-tabular")
        name_row.append(meta_lbl)
        text_col.append(name_row)

        path_lbl = Gtk.Label(label=info.display_path, xalign=0)
        path_lbl.add_css_class("caption")
        path_lbl.add_css_class("monospace")
        path_lbl.add_css_class("dim-label")
        path_lbl.set_ellipsize(3)
        path_lbl.set_tooltip_text(info.resolved_path or info.raw)
        text_col.append(path_lbl)

        if info.description:
            note_lbl = Gtk.Label(label=info.description, xalign=0)
            note_lbl.add_css_class("caption")
            note_lbl.set_wrap(True)
            text_col.append(note_lbl)
        row.append(text_col)

        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        btns.set_valign(Gtk.Align.CENTER)
        target_str = info.resolved_path or info.raw

        if info.exists:
            reveal_btn = Gtk.Button()
            rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            rbox.append(Gtk.Image.new_from_icon_name("folder-open-symbolic"))
            rbox.append(Gtk.Label(label="Open Folder" if info.is_dir else "Reveal in Files"))
            reveal_btn.set_child(rbox)
            reveal_btn.add_css_class("helios-rich-action-btn")
            if info.is_dir:
                reveal_btn.add_css_class("suggested-action")
            reveal_btn.set_tooltip_text(
                f"Open folder in Files: {target_str}"
                if info.is_dir
                else f"Reveal in Files: {target_str}"
            )
            reveal_btn.connect(
                "clicked",
                lambda b, p=target_str: b.activate_action(
                    "win.open-file-manager", GLib.Variant.new_string(p)
                ),
            )
            btns.append(reveal_btn)

        if info.previewable:
            prev_btn = Gtk.Button.new_from_icon_name("web-browser-symbolic")
            prev_btn.add_css_class("flat")
            prev_btn.add_css_class("circular")
            prev_btn.set_tooltip_text("Preview in Helios Browser")
            prev_btn.connect(
                "clicked",
                lambda b, p=target_str: b.activate_action(
                    "win.open-media", GLib.Variant.new_string(p)
                ),
            )
            btns.append(prev_btn)

        if info.external_openable:
            ext_btn = Gtk.Button.new_from_icon_name("document-open-symbolic")
            ext_btn.add_css_class("flat")
            ext_btn.add_css_class("circular")
            ext_btn.set_tooltip_text("Open with default application")
            ext_btn.connect(
                "clicked",
                lambda b, p=target_str: b.activate_action(
                    "win.open-external", GLib.Variant.new_string(p)
                ),
            )
            btns.append(ext_btn)

        copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        copy_btn.add_css_class("flat")
        copy_btn.add_css_class("circular")
        copy_btn.set_tooltip_text("Copy path")
        copy_btn.connect("clicked", lambda b, p=target_str: copy_text_with_feedback(b, p))
        btns.append(copy_btn)

        row.append(btns)
        return row


# --- Metrics / Stats Grid Card ----------------------------------------------


class MetricsCard(Gtk.Box):
    """Compact metric tiles with tabular numerals and semantic delta pills."""

    def __init__(self, block: MetricsBlock) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-metrics-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)

        if block.title:
            header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            header.add_css_class("helios-rich-header")
            lbl = Gtk.Label(label=block.title, xalign=0)
            lbl.add_css_class("caption-heading")
            lbl.set_hexpand(True)
            header.append(lbl)
            self.append(header)

        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_homogeneous(True)
        flow.set_min_children_per_line(2)
        flow.set_max_children_per_line(4)
        flow.set_column_spacing(8)
        flow.set_row_spacing(8)
        flow.set_margin_start(10)
        flow.set_margin_end(10)
        flow.set_margin_top(10)
        flow.set_margin_bottom(10)

        for item in block.items:
            tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            tile.add_css_class("helios-metric-tile")

            k_lbl = Gtk.Label(label=item.label, xalign=0)
            k_lbl.add_css_class("caption")
            k_lbl.add_css_class("dim-label")
            k_lbl.set_ellipsize(3)
            tile.append(k_lbl)

            val_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            v_lbl = Gtk.Label(label=item.value, xalign=0)
            v_lbl.add_css_class("title-3")
            v_lbl.add_css_class("helios-tabular")
            v_lbl.set_ellipsize(3)
            val_row.append(v_lbl)

            if item.delta:
                delta = Gtk.Label(label=item.delta)
                delta.add_css_class("caption")
                delta.add_css_class("helios-tone-pill")
                delta.add_css_class(f"helios-tone-{item.tone}")
                delta.set_valign(Gtk.Align.CENTER)
                val_row.append(delta)
            tile.append(val_row)

            if item.detail:
                det = Gtk.Label(label=item.detail, xalign=0)
                det.add_css_class("caption")
                det.add_css_class("dim-label")
                det.set_wrap(True)
                tile.append(det)

            flow.append(tile)
        self.append(flow)


# --- Visual Steps / Timeline Card -------------------------------------------


class StepsCard(Gtk.Box):
    """Structured step/timeline status list inside a chat bubble."""

    def __init__(self, block: StepsBlock, render_body: BodyRenderer) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-steps-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)

        if block.title:
            header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            header.add_css_class("helios-rich-header")
            lbl = Gtk.Label(label=block.title, xalign=0)
            lbl.add_css_class("caption-heading")
            lbl.set_hexpand(True)
            header.append(lbl)
            done = sum(1 for s in block.items if s.status == "done")
            count = Gtk.Label(label=f"{done}/{len(block.items)}")
            count.add_css_class("caption")
            count.add_css_class("dim-label")
            count.add_css_class("helios-tabular")
            header.append(count)
            self.append(header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.set_margin_start(12)
        body.set_margin_end(12)
        body.set_margin_top(10)
        body.set_margin_bottom(10)

        for item in block.items:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("helios-step-row")
            row.add_css_class(f"helios-step-{item.status}")

            marker = self._status_marker(item.status)
            marker.set_valign(Gtk.Align.START)
            marker.set_margin_top(2)
            row.append(marker)

            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            col.set_hexpand(True)

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            tlbl = Gtk.Label(label=item.title, xalign=0)
            tlbl.add_css_class("heading")
            tlbl.set_wrap(True)
            tlbl.set_hexpand(True)
            top.append(tlbl)

            if item.meta:
                mlbl = Gtk.Label(label=item.meta, xalign=1)
                mlbl.add_css_class("caption")
                mlbl.add_css_class("dim-label")
                mlbl.add_css_class("helios-tabular")
                top.append(mlbl)
            col.append(top)

            if item.detail:
                col.append(render_body(item.detail))

            row.append(col)
            body.append(row)
        self.append(body)

    @staticmethod
    def _status_marker(status: str) -> Gtk.Widget:
        icon_map = {
            "done": "object-select-symbolic",
            "warning": "dialog-warning-symbolic",
            "error": "dialog-error-symbolic",
        }
        if status in icon_map:
            ic = Gtk.Image.new_from_icon_name(icon_map[status])
            ic.set_pixel_size(14)
            ic.add_css_class("helios-step-icon")
            return ic
        dot = Gtk.Box()
        dot.add_css_class("helios-step-dot")
        dot.add_css_class(f"helios-step-dot-{status}")
        return dot


# --- Tabbed Content / Comparison Card ---------------------------------------


class TabsCard(Gtk.Box):
    """In-chat tabbed switcher with smooth crossfade transitions."""

    def __init__(self, block: TabsBlock, render_body: BodyRenderer) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-tabs-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("helios-rich-header")

        if block.title:
            tlbl = Gtk.Label(label=block.title, xalign=0)
            tlbl.add_css_class("caption-heading")
            tlbl.set_margin_end(6)
            header.append(tlbl)

        tab_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        tab_bar.add_css_class("helios-tabs-bar")
        tab_bar.set_hexpand(True)

        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        stack.set_transition_duration(FAST_MS)
        stack.set_vhomogeneous(False)

        first_group: Gtk.ToggleButton | None = None
        for idx, tab in enumerate(block.tabs):
            page_name = f"tab-{idx}"
            btn = Gtk.ToggleButton(label=tab.label)
            btn.add_css_class("flat")
            btn.add_css_class("helios-segment-btn")
            if first_group is None:
                first_group = btn
                btn.set_active(True)
            else:
                btn.set_group(first_group)
            btn.connect(
                "toggled",
                lambda b, name=page_name: stack.set_visible_child_name(name)
                if b.get_active()
                else None,
            )
            tab_bar.append(btn)

            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            page.set_margin_start(12)
            page.set_margin_end(12)
            page.set_margin_top(10)
            page.set_margin_bottom(10)
            page.append(render_body(tab.body))
            stack.add_named(page, page_name)

        header.append(tab_bar)
        self.append(header)
        stack.set_visible_child_name("tab-0")
        self.append(stack)


# --- Interactive Actions / Follow-up Prompt Card ----------------------------


class ActionsCard(Gtk.Box):
    """Action prompt card with browser, file-manager, copy, and composer buttons."""

    def __init__(self, block: ActionsBlock, render_body: BodyRenderer) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-actions-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)

        if block.title:
            header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            header.add_css_class("helios-rich-header")
            tlbl = Gtk.Label(label=block.title, xalign=0)
            tlbl.add_css_class("caption-heading")
            tlbl.set_hexpand(True)
            header.append(tlbl)
            self.append(header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.set_margin_start(12)
        body.set_margin_end(12)
        body.set_margin_top(8 if not block.title else 4)
        body.set_margin_bottom(10)

        if block.description:
            dlbl = Gtk.Label(label=block.description, xalign=0)
            dlbl.set_wrap(True)
            dlbl.add_css_class("dim-label")
            body.append(dlbl)
        if block.body:
            body.append(render_body(block.body))
        body.append(_action_flow(block.actions))
        self.append(body)


# --- Sandboxed Interactive HTML Preview Card --------------------------------


class HtmlPreviewCard(Gtk.Box):
    """Sandboxed offline-CSP HTML preview card with Preview/Source switcher."""

    def __init__(self, block: HtmlPreviewBlock) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-html-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)
        self._block = block
        self._webview = None

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("helios-rich-header")

        icon = Gtk.Image.new_from_icon_name("text-html-symbolic")
        icon.set_pixel_size(15)
        icon.add_css_class("dim-label")
        header.append(icon)

        title = Gtk.Label(label=block.title or "Interactive preview", xalign=0)
        title.add_css_class("caption-heading")
        title.set_ellipsize(3)
        title.set_hexpand(True)
        header.append(title)

        toggle_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        toggle_box.add_css_class("linked")
        prev_btn = Gtk.ToggleButton(label="Preview")
        prev_btn.add_css_class("flat")
        prev_btn.add_css_class("helios-segment-btn")
        src_btn = Gtk.ToggleButton(label="Source")
        src_btn.add_css_class("flat")
        src_btn.add_css_class("helios-segment-btn")
        src_btn.set_group(prev_btn)
        prev_btn.set_active(True)
        toggle_box.append(prev_btn)
        toggle_box.append(src_btn)
        header.append(toggle_box)

        pane_btn = Gtk.Button.new_from_icon_name("web-browser-symbolic")
        pane_btn.add_css_class("flat")
        pane_btn.add_css_class("circular")
        pane_btn.set_tooltip_text("Open in Helios Browser")
        pane_btn.connect("clicked", weak_callback(self, type(self)._on_open_in_pane))
        header.append(pane_btn)

        copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        copy_btn.add_css_class("flat")
        copy_btn.add_css_class("circular")
        copy_btn.set_tooltip_text("Copy HTML")
        copy_btn.connect("clicked", lambda btn: copy_text_with_feedback(btn, block.html))
        header.append(copy_btn)
        self.append(header)

        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        stack.set_transition_duration(BASE_MS)
        stack.set_vhomogeneous(False)

        self._preview_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._build_preview_placeholder()
        stack.add_named(self._preview_container, "preview")

        code = CodeBlock(block.html, "html")
        code.set_margin_top(0)
        code.set_margin_bottom(0)
        stack.add_named(code, "source")

        stack.set_visible_child_name("preview")
        prev_btn.connect(
            "toggled",
            lambda b: stack.set_visible_child_name("preview") if b.get_active() else None,
        )
        src_btn.connect(
            "toggled",
            lambda b: stack.set_visible_child_name("source") if b.get_active() else None,
        )
        self.append(stack)

        if block.auto_expand and _load_webkit() is not None:
            self._mount_sandboxed_webview()

    def _build_preview_placeholder(self) -> None:
        self._clear_preview()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.add_css_class("helios-inline-preview-gate")

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_col.set_hexpand(True)
        lbl = Gtk.Label(
            label=self._block.description or "Sandboxed interactive HTML preview (offline, isolated)",
            xalign=0,
        )
        lbl.set_wrap(True)
        lbl.add_css_class("caption")
        lbl.add_css_class("dim-label")
        text_col.append(lbl)
        box.append(text_col)

        if _load_webkit() is not None:
            run_btn = Gtk.Button(label="Render Inline")
            run_btn.add_css_class("suggested-action")
            run_btn.add_css_class("helios-rich-action-btn")
            run_btn.connect("clicked", weak_callback(self, lambda owner, *_: owner._mount_sandboxed_webview()))
            box.append(run_btn)

        open_btn = Gtk.Button(label="Open in Browser")
        open_btn.add_css_class("helios-rich-action-btn")
        open_btn.connect("clicked", weak_callback(self, type(self)._on_open_in_pane))
        box.append(open_btn)
        self._preview_container.append(box)

    def _clear_preview(self) -> None:
        while (child := self._preview_container.get_first_child()) is not None:
            self._preview_container.remove(child)

    def _mount_sandboxed_webview(self) -> None:
        self.shutdown()
        self._clear_preview()
        WebKit = _load_webkit()
        if WebKit is None:
            return
        dark = bool(Adw.StyleManager.get_default().get_dark())
        doc = build_sandboxed_html_document(self._block.html, dark=dark)
        view = WebKit.WebView()
        view.set_hexpand(True)
        view.set_size_request(-1, self._block.height)
        settings = view.get_settings()
        if settings is not None:
            settings.set_enable_javascript(True)
            settings.set_enable_developer_extras(False)
        view.load_html(doc, "about:blank")
        self._webview = view
        self._preview_container.append(view)

    def _on_open_in_pane(self, btn: Gtk.Widget) -> None:
        dark = bool(Adw.StyleManager.get_default().get_dark())
        doc = build_sandboxed_html_document(self._block.html, dark=dark)
        cached = media.cached_document_path(doc, suffix=".html")
        if cached is not None:
            btn.activate_action("win.open-media", GLib.Variant.new_string(str(cached)))

    def shutdown(self) -> None:
        if self._webview is not None:
            try:
                self._webview.stop_loading()
                if hasattr(self._webview, "terminate_web_process"):
                    self._webview.terminate_web_process()
            except Exception:
                pass
            self._webview = None


# --- Universal Extensible Rich Card -----------------------------------------


class GenericRichCard(Gtk.Box):
    """Flexible agent card: header, badge, optional image, markdown body, KV grid, actions."""

    def __init__(
        self,
        block: RichCardBlock,
        render_body: BodyRenderer,
        *,
        cwd: str = "",
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-agent-card")
        self.add_css_class(f"helios-card-tone-{block.tone}")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)

        if block.title or block.badge or block.subtitle:
            header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            header.add_css_class("helios-rich-header")

            if block.icon:
                ic = Gtk.Image.new_from_icon_name(block.icon)
                ic.set_pixel_size(16)
                ic.add_css_class("dim-label")
                header.append(ic)

            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            col.set_hexpand(True)
            if block.title:
                tlbl = Gtk.Label(label=block.title, xalign=0)
                tlbl.add_css_class("heading")
                tlbl.set_wrap(True)
                col.append(tlbl)
            if block.subtitle:
                slbl = Gtk.Label(label=block.subtitle, xalign=0)
                slbl.add_css_class("caption")
                slbl.add_css_class("dim-label")
                slbl.set_wrap(True)
                col.append(slbl)
            header.append(col)

            if block.badge:
                badge = Gtk.Label(label=block.badge)
                badge.add_css_class("caption")
                badge.add_css_class("helios-tone-pill")
                badge.add_css_class(f"helios-tone-{block.tone}")
                badge.set_valign(Gtk.Align.CENTER)
                header.append(badge)
            self.append(header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.set_margin_start(12)
        body.set_margin_end(12)
        body.set_margin_top(10)
        body.set_margin_bottom(10)

        if block.image:
            img_path = resolve_local_image(block.image, cwd)
            if img_path is not None:
                loaded = load_scaled_image(img_path, max_w=520, max_h=240)
                if loaded is not None:
                    tex, dw, dh, _nw, _nh = loaded
                    pic = Gtk.Picture.new_for_paintable(tex)
                    pic.set_content_fit(Gtk.ContentFit.CONTAIN)
                    pic.set_can_shrink(True)
                    pic.set_size_request(min(dw, 520), min(dh, 240))
                    body.append(pic)

        if block.body:
            body.append(render_body(block.body))

        if block.fields:
            grid = Gtk.Grid()
            grid.set_column_spacing(16)
            grid.set_row_spacing(6)
            grid.add_css_class("helios-kv-grid")
            for row_idx, (k, v) in enumerate(block.fields):
                kl = Gtk.Label(label=k, xalign=0)
                kl.add_css_class("caption-heading")
                kl.add_css_class("dim-label")
                vl = Gtk.Label(label=v, xalign=0)
                vl.set_wrap(True)
                vl.set_selectable(True)
                vl.set_focusable(False)
                vl.set_can_focus(False)
                vl.set_hexpand(True)
                grid.attach(kl, 0, row_idx, 1, 1)
                grid.attach(vl, 1, row_idx, 1, 1)
            body.append(grid)

        if block.actions:
            body.append(_action_flow(block.actions))

        self.append(body)


def copy_button_flash(button: Gtk.Button, restore_icon: str = "edit-copy-symbolic") -> None:
    """Re-export for convenience."""
    flash_copied(button, restore_icon=restore_icon)


# --- Interactive Playtest Build Card ----------------------------------------


class PlaytestCard(Gtk.Box):
    """One-click launcher card for a registered local interactive playtest build."""

    def __init__(self, block: PlaytestBlock, *, cwd: str = "") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("helios-rich-card")
        self.add_css_class("helios-playtest-card")
        self.add_css_class("helios-rich-enter")
        self.set_hexpand(True)
        self._block = block
        self._cwd = cwd

        slot = playtest.load_slot(block.slot)
        rev_id = block.revision or (slot.current if slot else "")
        rev = slot.revisions.get(rev_id) if (slot and rev_id) else None
        compare_id = block.compare or (rev.compare_default if rev else "")
        compare_rev = (
            slot.revisions.get(compare_id)
            if (slot and compare_id and compare_id != rev_id)
            else None
        )
        running = playtest.active_run_info(slot) if slot else None
        self._targets = list(rev.targets) if rev else []
        default_target = block.target or (rev.default_target if rev else "")
        self._selected_target = default_target

        # Header
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("helios-rich-header")
        header.add_css_class("helios-playtest-header")

        icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
        icon.set_pixel_size(16)
        icon.add_css_class("helios-playtest-icon")
        header.append(icon)

        title_text = (
            block.title
            or (f"{slot.title} · {rev.label}" if slot and rev else "")
            or (slot.title if slot else "")
            or f"Playtest · {block.slot}"
        )
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        col.set_hexpand(True)
        title_lbl = Gtk.Label(label=title_text, xalign=0)
        title_lbl.add_css_class("heading")
        title_lbl.set_ellipsize(3)
        col.append(title_lbl)

        sub_parts: list[str] = []
        if rev is not None:
            sub_parts.append(rev.label)
            if rev.git_sha:
                sub_parts.append(rev.git_sha[:8])
            if rev.built_at:
                sub_parts.append(rev.built_at.replace("T", " ").rstrip("Z")[:16] + " UTC")
        elif slot is not None:
            sub_parts.append(f"Slot {slot.slot}")
        else:
            sub_parts.append(f"Slot {block.slot} · not staged")
        sub_lbl = Gtk.Label(label=" · ".join(sub_parts), xalign=0)
        sub_lbl.add_css_class("caption")
        sub_lbl.add_css_class("dim-label")
        sub_lbl.add_css_class("helios-tabular")
        sub_lbl.set_ellipsize(3)
        col.append(sub_lbl)
        header.append(col)

        if rev is None:
            badge_text, badge_tone = "Not staged", "warning"
        elif running and running.get("revision") == rev.id:
            badge_text, badge_tone = "Running", "success"
        elif slot and slot.current == rev.id:
            badge_text, badge_tone = "Latest", "accent"
        else:
            badge_text, badge_tone = "Archived build", "neutral"
        badge = Gtk.Label(label=badge_text)
        badge.add_css_class("caption")
        badge.add_css_class("helios-tone-pill")
        badge.add_css_class(f"helios-tone-{badge_tone}")
        badge.set_valign(Gtk.Align.CENTER)
        header.append(badge)
        self.append(header)

        # Body
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.add_css_class("helios-playtest-body")

        img_src = block.image or (rev.preview_image if rev else "")
        if img_src:
            img_path = resolve_local_image(img_src, cwd)
            if img_path is not None:
                loaded = load_scaled_image(img_path, max_w=540, max_h=230)
                if loaded is not None:
                    tex, dw, dh, _nw, _nh = loaded
                    pic = Gtk.Picture.new_for_paintable(tex)
                    pic.set_content_fit(Gtk.ContentFit.CONTAIN)
                    pic.set_can_shrink(True)
                    pic.set_size_request(min(dw, 540), min(dh, 230))
                    pic.add_css_class("helios-browser-thumb")
                    lb_item = LightboxItem(
                        title=title_text,
                        subtitle=rev.label if rev else block.slot,
                        texture_loader=lambda p=img_path: load_full_texture(p),
                        file_path=img_path,
                        open_target=str(img_path),
                    )
                    thumb_btn = Gtk.Button(child=pic)
                    thumb_btn.add_css_class("flat")
                    thumb_btn.add_css_class("helios-media-stage")
                    thumb_btn.set_tooltip_text("Expand preview image")
                    thumb_btn.connect("clicked", lambda b, it=lb_item: present_media_lightbox(b, [it]))
                    body.append(thumb_btn)

        summary = block.summary or (rev.summary if rev else "")
        if summary:
            sum_lbl = Gtk.Label(label=summary, xalign=0)
            sum_lbl.set_wrap(True)
            sum_lbl.set_wrap_mode(2)
            body.append(sum_lbl)

        if rev is None:
            miss = Gtk.Label(
                label=f"Build revision '{rev_id or 'latest'}' is not staged in slot '{block.slot}'. "
                      "Push a build to this slot to enable one-click play.",
                xalign=0,
            )
            miss.set_wrap(True)
            miss.add_css_class("caption")
            miss.add_css_class("dim-label")
            body.append(miss)
            self.append(body)
            return

        # Optional target/map selector when multiple maps/scenarios exist
        if self._targets:
            trow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            trow.add_css_class("helios-playtest-target-row")
            tlbl = Gtk.Label(label="Map / Scenario", xalign=0)
            tlbl.add_css_class("caption-heading")
            tlbl.add_css_class("dim-label")
            trow.append(tlbl)

            labels = [t.label for t in self._targets]
            dropdown = Gtk.DropDown.new_from_strings(labels)
            dropdown.set_hexpand(True)
            sel_idx = 0
            for idx, tgt in enumerate(self._targets):
                if tgt.id == self._selected_target:
                    sel_idx = idx
                    break
            dropdown.set_selected(sel_idx)
            self._selected_target = self._targets[sel_idx].id

            def _on_target_changed(dd: Gtk.DropDown, _pspec) -> None:
                idx = dd.get_selected()
                if 0 <= idx < len(self._targets):
                    self._selected_target = self._targets[idx].id

            dropdown.connect("notify::selected", _on_target_changed)
            trow.append(dropdown)
            body.append(trow)

        # Action buttons
        actions_flow = Gtk.FlowBox()
        actions_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        actions_flow.set_homogeneous(False)
        actions_flow.set_max_children_per_line(6)
        actions_flow.set_column_spacing(8)
        actions_flow.set_row_spacing(6)
        actions_flow.add_css_class("helios-rich-actions-row")

        play_btn = Gtk.Button()
        pbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        pbox.append(Gtk.Image.new_from_icon_name("media-playback-start-symbolic"))
        pbox.append(Gtk.Label(label=f"Play {rev.label}"))
        play_btn.set_child(pbox)
        play_btn.add_css_class("suggested-action")
        play_btn.add_css_class("helios-rich-action-btn")
        play_btn.set_tooltip_text(f"Launch native interactive build ({rev.id})")
        play_btn.connect(
            "clicked",
            weak_callback(self, lambda owner, btn: owner._trigger(btn, rev.id, "launch")),
        )
        actions_flow.append(play_btn)

        if compare_rev is not None:
            cmp_btn = Gtk.Button()
            cbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            cbox.append(Gtk.Image.new_from_icon_name("media-playlist-repeat-symbolic"))
            cbox.append(Gtk.Label(label=f"Compare · {compare_rev.label}"))
            cmp_btn.set_child(cbox)
            cmp_btn.add_css_class("helios-rich-action-btn")
            cmp_btn.set_tooltip_text(f"Switch playtest window to baseline ({compare_rev.id}) at the same map")
            cmp_btn.connect(
                "clicked",
                weak_callback(self, lambda owner, btn, rid=compare_rev.id: owner._trigger(btn, rid, "launch")),
            )
            actions_flow.append(cmp_btn)

        if slot and slot.supports_remote:
            rem_btn = Gtk.Button()
            rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            rbox.append(Gtk.Image.new_from_icon_name("preferences-desktop-remote-desktop-symbolic"))
            rbox.append(Gtk.Label(label="Remote Stage"))
            rem_btn.set_child(rbox)
            rem_btn.add_css_class("helios-rich-action-btn")
            rem_btn.set_tooltip_text("Launch in remote stage session")
            rem_btn.connect(
                "clicked",
                weak_callback(self, lambda owner, btn: owner._trigger(btn, rev.id, "remote")),
            )
            actions_flow.append(rem_btn)

        if block.video:
            clip_btn = _build_action_button(
                ActionItem(
                    label="Watch Clip",
                    kind="browser",
                    target=block.video,
                    style="secondary",
                    icon="video-x-generic-symbolic",
                )
            )
            actions_flow.append(clip_btn)

        if rev.build_dir:
            folder_btn = _build_action_button(
                ActionItem(
                    label="Build Folder",
                    kind="files",
                    target=rev.build_dir,
                    style="secondary",
                    icon="folder-open-symbolic",
                )
            )
            actions_flow.append(folder_btn)

        stop_btn = Gtk.Button()
        sbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sbox.append(Gtk.Image.new_from_icon_name("media-playback-stop-symbolic"))
        sbox.append(Gtk.Label(label="Stop"))
        stop_btn.set_child(sbox)
        stop_btn.add_css_class("flat")
        stop_btn.add_css_class("helios-rich-action-btn")
        stop_btn.set_tooltip_text("Close the running playtest window")
        stop_btn.connect(
            "clicked",
            weak_callback(self, lambda owner, btn: owner._trigger(btn, "", "stop")),
        )
        actions_flow.append(stop_btn)

        body.append(actions_flow)

        controls = block.controls_hint or rev.controls_hint
        if controls:
            ctrl_lbl = Gtk.Label(label=controls, xalign=0)
            ctrl_lbl.set_wrap(True)
            ctrl_lbl.add_css_class("caption")
            ctrl_lbl.add_css_class("dim-label")
            ctrl_lbl.add_css_class("helios-playtest-controls")
            body.append(ctrl_lbl)

        self.append(body)

    def _trigger(self, btn: Gtk.Widget, revision_id: str, action: str) -> None:
        payload = json.dumps({
            "slot": self._block.slot,
            "revision": revision_id,
            "target": self._selected_target if action != "stop" else "",
            "action": action,
        })
        btn.activate_action("win.launch-playtest", GLib.Variant.new_string(payload))
