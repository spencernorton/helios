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


def test_workspace_switcher_has_three_core_tabs_and_updates_background_count() -> None:
    _gtk_or_skip()
    import types
    gi.require_version("Adw", "1")
    from gi.repository import Adw
    from helios.window_workspace import WindowWorkspaceMixin

    class _DummyWindow(WindowWorkspaceMixin):
        def __init__(self) -> None:
            self._destroyed = False
            self._show_context = True
            self._right_pages = ("changes", "terminal", "background")
            self._right_stack = Adw.ViewStack()
            self._right_stack.add_titled(Gtk.Box(), "changes", "Changes")
            self._right_stack.add_titled(Gtk.Box(), "terminal", "Terminal")
            self._right_stack.add_titled(Gtk.Box(), "background", "Background")
            self._right_stack.set_visible_child_name("changes")
            self._right_dirty = set()
            self._saved = {}
            self._ui_state = types.SimpleNamespace(
                set=lambda k, v: self._saved.__setitem__(k, v),
            )
            self._context_btn = Gtk.ToggleButton()
            self._background = types.SimpleNamespace(
                rows=[],
                show_tasks=lambda _drv, rows: self._background.rows.append(rows),
            )
            self._drv = object()
            self._drv_is_current = lambda drv: drv is self._drv

    win = _DummyWindow()
    switcher = win._build_workspace_switcher("changes")
    assert switcher.has_css_class("helios-workspace-switcher")
    assert tuple(win._right_tab_buttons.keys()) == ("changes", "terminal", "background")
    assert win._right_tab_buttons["changes"].get_active()

    win._right_tab_buttons["terminal"].set_active(True)
    assert win._right_stack.get_visible_child_name() == "terminal"

    win._on_background_tasks(win._drv, [{"task_id": "t1"}, {"task_id": "t2"}])
    assert win._right_tab_buttons["background"].get_label() == "Background · 2"
    assert win._context_btn.has_css_class("helios-has-background")

    win._on_background_tasks(win._drv, [])
    assert win._right_tab_buttons["background"].get_label() == "Background"
    assert not win._context_btn.has_css_class("helios-has-background")


def test_workspace_paned_reparents_between_wide_and_compact_layouts() -> None:
    _gtk_or_skip()
    import types
    gi.require_version("Adw", "1")
    from gi.repository import Adw
    from helios.window_workspace import WindowWorkspaceMixin

    class _DummyWindow(WindowWorkspaceMixin):
        def __init__(self) -> None:
            self._destroyed = False
            self._compact_layout = False
            self._show_context = True
            self._right_pane_width = 480
            self._saved = {}
            self._ui_state = types.SimpleNamespace(
                set=lambda k, v: self._saved.__setitem__(k, v),
            )
            self._right_box = Gtk.Box()
            self._workspace_paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            self._workspace_paned.set_start_child(Gtk.Box())
            self._workspace_paned.set_end_child(self._right_box)
            self._outer = Adw.OverlaySplitView()
            self._outer.set_content(self._workspace_paned)
            self._outer.set_collapsed(False)
            self._outer.set_show_sidebar(False)

    win = _DummyWindow()
    assert win._clamp_right_pane_width(120) == 280
    assert win._clamp_right_pane_width(9999) == 720
    assert win._clamp_right_pane_width(480) == 480

    # Wide -> compact moves _right_box into _outer overlay drawer.
    win._compact_layout = True
    win._sync_right_layout(True)
    assert win._outer.get_collapsed() is True
    assert win._outer.get_show_sidebar() is True
    assert win._outer.get_sidebar() is win._right_box
    assert win._workspace_paned.get_end_child() is None

    # Compact -> wide moves _right_box back into resizable _workspace_paned.
    win._compact_layout = False
    win._sync_right_layout(False)
    assert win._outer.get_collapsed() is False
    assert win._outer.get_show_sidebar() is False
    assert win._outer.get_sidebar() is None
    assert win._workspace_paned.get_end_child() is win._right_box
    assert win._right_box.get_parent() is win._workspace_paned
    assert win._right_box.get_visible() is True

    # Toggling hidden in wide mode hides _right_box without touching _outer overlay.
    win._set_right_pane_visible(False)
    assert win._right_box.get_visible() is False
    assert win._saved["panel_context"] is False


def test_handoff_target_works_without_shared_context_pane() -> None:
    _gtk_or_skip()
    import types
    from helios.window_goal import GoalWorkMixin

    requested = []
    session = types.SimpleNamespace(session_id="sess-1", path="/tmp/sess-1.jsonl")
    win = types.SimpleNamespace(
        _destroyed=False,
        _handoff_target=session,
        _on_handoff_requested=lambda _pane, sess: requested.append(sess),
    )
    GoalWorkMixin._request_handoff_from_header(win)
    assert requested == [session]


def test_main_window_does_not_mount_retired_right_panes() -> None:
    """Static guard ensuring retired panes are not eagerly constructed in MainWindow."""
    from pathlib import Path

    src = Path(__file__).resolve().parent.parent / "src" / "helios" / "main_window.py"
    text = src.read_text(encoding="utf-8")
    for retired in (
        "self._plan = PlanPane()",
        "self._missions = MissionPane()",
        "self._context = ContextPane()",
        "self._capabilities = CapabilitiesPane()",
        "self._shared = SharedContextPane()",
    ):
        assert retired not in text, f"Retired pane should not be constructed in MainWindow: {retired}"
    assert 'self._right_pages = ("changes", "terminal", "background")' in text
