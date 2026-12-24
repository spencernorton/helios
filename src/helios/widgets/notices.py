"""Transient window notices and readable, inline provider failures."""

from __future__ import annotations

from typing import Callable, Literal

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from helios.widgets._motion import FAST_MS

NoticeKind = Literal["info", "success", "warning", "error"]

_ICONS: dict[NoticeKind, str] = {
    "info": "dialog-information-symbolic",
    "success": "object-select-symbolic",
    "warning": "dialog-warning-symbolic",
    "error": "dialog-error-symbolic",
}


def _notice_icon(kind: NoticeKind) -> Gtk.Image:
    image = Gtk.Image.new_from_icon_name(_ICONS[kind])
    image.set_pixel_size(16)
    image.set_valign(Gtk.Align.START)
    image.add_css_class("helios-notice-icon")
    return image


def _notice_button(icon: str, label: str) -> Gtk.Button:
    button = Gtk.Button.new_from_icon_name(icon)
    button.add_css_class("flat")
    button.add_css_class("helios-notice-button")
    button.set_valign(Gtk.Align.START)
    button.set_tooltip_text(label)
    button.update_property([Gtk.AccessibleProperty.LABEL], [label])
    return button


class WindowNotice(Gtk.Revealer):
    """One quiet message above the conversation, without moving keyboard focus."""

    def __init__(self) -> None:
        super().__init__(
            halign=Gtk.Align.END,
            valign=Gtk.Align.START,
            transition_type=Gtk.RevealerTransitionType.CROSSFADE,
            transition_duration=FAST_MS,
        )
        self.set_margin_top(14)
        self.set_margin_start(14)
        self.set_margin_end(16)
        self.set_child_visible(False)
        self._timeout_id = 0
        self._kind: NoticeKind = "info"

        self._card = Gtk.Box(spacing=10)
        self._card.set_accessible_role(Gtk.AccessibleRole.STATUS)
        self._card.add_css_class("helios-notice")
        self._card.add_css_class("helios-notice-info")
        self.set_child(self._card)

        self._icon = _notice_icon("info")
        self._card.append(self._icon)
        self._text = Gtk.Label(xalign=0, wrap=True, valign=Gtk.Align.CENTER, hexpand=True)
        self._text.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._text.set_width_chars(14)
        self._text.set_max_width_chars(46)
        self._text.set_lines(4)
        self._text.set_ellipsize(Pango.EllipsizeMode.END)
        self._card.append(self._text)

        self._button = Gtk.Button(valign=Gtk.Align.START, visible=False)
        self._button.add_css_class("helios-notice-action")
        self._button.connect("clicked", self._on_button)
        self._on_action: Callable[[], None] | None = None
        self._card.append(self._button)

        dismiss = _notice_button("window-close-symbolic", "Dismiss message")
        dismiss.connect("clicked", lambda *_: self.dismiss())
        self._card.append(dismiss)
        self.connect("notify::child-revealed", self._on_child_revealed)

    def show_message(
        self, text: str, *, timeout: int, kind: NoticeKind,
        action: tuple[str, Callable[[], None]] | None = None,
    ) -> None:
        """``action`` is the label of a button and what it does."""
        self._cancel_timeout()
        label, self._on_action = action or ("", None)
        self._button.set_label(label)
        self._button.set_visible(action is not None)
        self._card.remove_css_class(f"helios-notice-{self._kind}")
        self._kind = kind
        self._card.add_css_class(f"helios-notice-{kind}")
        self._icon.set_from_icon_name(_ICONS[kind])
        self._text.set_text(text)
        self._text.set_tooltip_text(text)
        self.set_child_visible(True)
        self.set_reveal_child(True)
        if hasattr(self._card, "announce"):
            priority = (
                Gtk.AccessibleAnnouncementPriority.HIGH
                if kind == "error"
                else Gtk.AccessibleAnnouncementPriority.MEDIUM
            )
            self._card.announce(text, priority)
        if timeout > 0:
            self._timeout_id = GLib.timeout_add(timeout * 1000, self._on_timeout)

    def dismiss(self) -> None:
        self._cancel_timeout()
        self.set_reveal_child(False)
        # Also handle dismissal partway through the opening animation, when
        # child-revealed may already be false.
        self._on_child_revealed()

    def _on_button(self, _button: Gtk.Button) -> None:
        action = self._on_action
        self.dismiss()
        if action is not None:
            action()

    def _on_child_revealed(self, *_args) -> None:
        if not self.get_child_revealed() and not self.get_reveal_child():
            self.set_child_visible(False)

    def _cancel_timeout(self) -> None:
        if self._timeout_id:
            GLib.source_remove(self._timeout_id)
            self._timeout_id = 0

    def _on_timeout(self) -> bool:
        self._timeout_id = 0
        self.dismiss()
        return GLib.SOURCE_REMOVE


class TurnError(Gtk.Box):
    """Keep the complete provider message in the conversation where it occurred."""

    def __init__(self, message: str) -> None:
        super().__init__(spacing=10)
        self.add_css_class("helios-notice")
        self.add_css_class("helios-notice-error")
        self.add_css_class("helios-turn-error")
        self.append(_notice_icon("error"))

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        title = Gtk.Label(label="Provider error", xalign=0)
        title.add_css_class("heading")
        content.append(title)
        detail = Gtk.Label(label=message, xalign=0, wrap=True, selectable=True)
        detail.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        content.append(detail)
        self.append(content)

        copy = _notice_button("edit-copy-symbolic", "Copy error")
        copy.connect("clicked", lambda button: button.get_clipboard().set(message))
        self.append(copy)
