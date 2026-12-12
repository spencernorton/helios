"""Clipboard feedback shared by code blocks, rich cards and media."""

from __future__ import annotations

from gi.repository import GLib, Gtk


def _cancel_feedback(button: Gtk.Button) -> None:
    if timer := getattr(button, "_helios_copy_timer", 0):
        button._helios_copy_timer = 0
        GLib.source_remove(timer)


def flash_copied(
    button: Gtk.Button, *, icon: Gtk.Image | None = None,
    restore_icon: str = "edit-copy-symbolic",
) -> None:
    """Briefly show a checkmark, preserving custom button contents."""
    if not hasattr(button, "_helios_copy_timer"):
        button.connect("destroy", _cancel_feedback)
    _cancel_feedback(button)
    set_icon = icon.set_from_icon_name if icon is not None else button.set_icon_name
    set_icon("object-select-symbolic")
    button.add_css_class("helios-copy-confirmed")

    def restore() -> bool:
        button._helios_copy_timer = 0
        set_icon(restore_icon)
        button.remove_css_class("helios-copy-confirmed")
        return False

    button._helios_copy_timer = GLib.timeout_add(1200, restore)


def copy_text_with_feedback(
    button: Gtk.Button, text: str, *, icon: Gtk.Image | None = None,
    restore_icon: str = "edit-copy-symbolic",
) -> None:
    display = button.get_display()
    if display is not None and text:
        display.get_clipboard().set(text)
        flash_copied(button, icon=icon, restore_icon=restore_icon)
