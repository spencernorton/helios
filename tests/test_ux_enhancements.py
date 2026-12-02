"""Focused regressions for brand icon, composer alignment, and toolbar polish."""

from __future__ import annotations

import importlib.resources

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402


def _gtk_or_skip() -> None:
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("GTK display unavailable")


def test_brand_icon_is_packaged_and_registered() -> None:
    _gtk_or_skip()
    from helios.app import register_app_icons
    from helios.resources.icons import BRAND_ICON_NAME

    display = Gdk.Display.get_default()
    assert register_app_icons(display) is True
    assert Gtk.IconTheme.get_for_display(display).has_icon(BRAND_ICON_NAME)
    svg = importlib.resources.files("helios.resources.icons").joinpath(
        f"{BRAND_ICON_NAME}.svg"
    ).read_text(encoding="utf-8")
    assert 'viewBox="0 0 16 16"' in svg


def test_composer_placeholder_aligns_with_textview_and_readonly_disables_shot() -> None:
    _gtk_or_skip()
    from helios.widgets.composer import Composer

    composer = Composer()
    try:
        assert composer._placeholder.get_margin_top() == composer._textview.get_top_margin()
        assert composer._placeholder.get_margin_start() == composer._textview.get_left_margin()
        assert composer._placeholder.get_margin_end() == composer._textview.get_right_margin()
        assert composer._textview.get_parent().has_css_class("helios-composer-scroller")

        composer.set_read_only(True)
        assert not composer._shot_btn.get_sensitive()
        assert not composer._attach_btn.get_sensitive()
        assert not composer._commands_btn.get_sensitive()
    finally:
        composer.shutdown()


def test_toolbar_has_no_fixed_width_permission_void_and_centers_children() -> None:
    _gtk_or_skip()
    from helios.widgets.chat_toolbar import ChatToolbar

    toolbar = ChatToolbar()
    try:
        assert toolbar._permission_label.get_width_chars() == -1
        assert toolbar._effort_label.get_width_chars() == -1
        assert toolbar._workflow_label.get_width_chars() == -1
        assert toolbar._model_btn.get_valign() == Gtk.Align.CENTER
        assert toolbar._execution_btn.get_valign() == Gtk.Align.CENTER
        assert toolbar._context_meter.get_valign() == Gtk.Align.CENTER
    finally:
        toolbar.shutdown()
