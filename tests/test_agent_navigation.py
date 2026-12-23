"""Tests for browser scripts, external CDP bridge, and opt-in OS navigation."""

from __future__ import annotations

import types
from pathlib import Path

import pytest

from helios.backend import (
    browser_scripts,
    browser_tools,
    external_browser,
    os_navigator,
    ui_state,
)
from helios.desktop import MAC, WINDOWS


def test_browser_tools_advertise_full_navigation_and_os_contract() -> None:
    expected = {
        "browser_open",
        "browser_navigate",
        "browser_read",
        "browser_snapshot",
        "browser_screenshot",
        "browser_click",
        "browser_hover",
        "browser_type",
        "browser_select",
        "browser_scroll",
        "browser_press_key",
        "browser_wait_for",
        "browser_eval",
        "browser_console",
        "browser_network",
        "browser_tabs",
        "browser_select_tab",
        "browser_close_tab",
        "external_browser_status",
        "external_browser_open",
        "external_browser_snapshot",
        "external_browser_click",
        "external_browser_type",
        "external_browser_screenshot",
        "external_browser_close_tab",
        "desktop_windows",
        "desktop_inspect",
        "desktop_click",
        "desktop_type",
        "desktop_open_app",
        "desktop_screenshot",
    }
    if MAC or WINDOWS:  # Helios drives other apps on Linux only
        expected = {name for name in expected if not name.startswith("desktop_")}
        assert not any(name.startswith("desktop_") for name in browser_tools.TOOL_NAMES)
        assert "desktop_*" not in browser_tools.INSTRUCTIONS
    assert expected <= browser_tools.TOOL_NAMES
    assert browser_tools.READ_ONLY_TOOLS & expected <= browser_tools.TOOL_NAMES


def test_browser_tools_unregister_scope_evicts_tokens() -> None:
    browser_tools.publish("unix:path=/tmp/test-bus")
    try:
        scope_a = object()
        scope_b = object()
        entry_a = browser_tools.server_entry("/proj/a", "Claude", scope=scope_a)
        entry_b = browser_tools.server_entry("/proj/b", "Claude", scope=scope_b)
        assert entry_a and entry_b
        tok_a = entry_a["args"][-1]
        tok_b = entry_b["args"][-1]
        assert browser_tools.session_for(tok_a)[2] is scope_a
        assert browser_tools.unregister_scope(scope_a) == 1
        assert browser_tools.session_for(tok_a) is None
        assert browser_tools.session_for(tok_b)[2] is scope_b
    finally:
        browser_tools.publish("")


def test_browser_scripts_include_phantom_cursor_and_ref_helpers() -> None:
    snap = browser_scripts.snapshot_script(max_elements=50, include_text=True, annotate=True)
    assert "__helios_phantom_host" in snap
    assert "showMarks" in snap
    assert "shadowRoot" in snap

    click = browser_scripts.click_script(ref="e4", double_click=True, phantom=True)
    assert '"e4"' in click
    assert "Double-click" in click

    sel = browser_scripts.select_script(ref="e2", label="Release", phantom=True)
    assert "HTMLSelectElement" in sel


def test_external_browser_refuses_non_loopback_cdp_websocket() -> None:
    with pytest.raises(ValueError, match="loopback"):
        external_browser._LocalCdpSocket("ws://example.com:9222/devtools/page/1")


def test_external_browser_status_returns_structured_inventory(monkeypatch) -> None:
    monkeypatch.setattr(external_browser, "discover_cdp_endpoints", lambda: [])
    res = external_browser.handle_tool("external_browser_status", {})
    assert res["ok"] is True
    assert isinstance(res["installed"], list)
    assert isinstance(res["summary"], str) and res["summary"]


def test_os_navigator_fails_closed_when_disabled(tmp_path: Path, monkeypatch) -> None:
    store = ui_state.UiStateStore(tmp_path / "ui-state.json")
    monkeypatch.setattr(ui_state, "store", lambda: store)
    res = os_navigator.handle_tool("desktop_windows", {})
    assert res["ok"] is False
    assert "Settings -> Tools" in res["error"]


def test_os_navigator_inspect_and_semantic_click_with_phantom_callback(
    tmp_path: Path, monkeypatch
) -> None:
    store = ui_state.UiStateStore(tmp_path / "ui-state.json")
    store.set(ui_state.OS_AGENT_ENABLED_KEY, True)
    monkeypatch.setattr(ui_state, "store", lambda: store)

    clicked: list[int] = []
    phantom_events: list[tuple[str, int, int, str]] = []

    class FakeExtent:
        def __init__(self, x, y, w, h):
            self.x, self.y, self.width, self.height = x, y, w, h

    class FakeComp:
        def __init__(self, rect):
            self._rect = rect

        def get_extents(self, _coord_type):
            return FakeExtent(*self._rect)

        def grab_focus(self):
            return True

    class FakeAction:
        def get_n_actions(self):
            return 1

        def do_action(self, idx):
            clicked.append(idx)
            return True

    class FakeNode:
        def __init__(self, name, role, rect, children=(), actionable=False):
            self._name = name
            self._role = role
            self._rect = rect
            self._children = list(children)
            self._actionable = actionable

        def get_name(self):
            return self._name

        def get_role_name(self):
            return self._role

        def get_child_count(self):
            return len(self._children)

        def get_child_at_index(self, i):
            return self._children[i]

        def get_component_iface(self):
            return FakeComp(self._rect)

        def get_action_iface(self):
            return FakeAction() if self._actionable else None

    btn = FakeNode("Save Changes", "push button", (100, 200, 120, 40), actionable=True)
    win = FakeNode("Editor Window", "frame", (0, 0, 800, 600), [btn])
    app = FakeNode("TextEditor", "application", (0, 0, 0, 0), [win])
    desktop = FakeNode("main", "desktop frame", (0, 0, 1920, 1080), [app])

    fake_atspi = types.SimpleNamespace(
        CoordType=types.SimpleNamespace(SCREEN=0),
        get_desktop=lambda _idx: desktop,
    )
    os_navigator.register_atspi_loader(lambda: fake_atspi)
    try:
        listed = os_navigator.handle_tool("desktop_windows", {})
        assert listed["ok"] is True
        assert listed["windows"][0]["app"] == "TextEditor"

        inspected = os_navigator.handle_tool("desktop_inspect", {"app": "TextEditor"})
        assert inspected["ok"] is True
        assert len(inspected["elements"]) == 1
        ref = inspected["elements"][0]["ref"]
        assert inspected["elements"][0]["name"] == "Save Changes"

        act = os_navigator.handle_tool(
            "desktop_click",
            {"ref": ref},
            on_phantom=lambda v, x, y, lbl: phantom_events.append((v, x, y, lbl)),
        )
        assert act["ok"] is True
        assert act["method"] == "atspi-action"
        assert clicked == [0]
        assert phantom_events == [("Click", 160, 220, "Save Changes")]
    finally:
        os_navigator.register_atspi_loader(None)
