"""The agent-facing contract of the browser and OS navigation tools, GTK-free.

Every provider reaches Helios the same way: its CLI launches the
``helios-browser-mcp`` stdio server, which forwards each tool call over the
session bus to the Helios process that spawned the CLI. The window publishes
the bus address once its D-Bus object is registered; until then (no WebKit,
headless tests) :func:`server_entry` returns ``None`` and nothing is injected.
"""

from __future__ import annotations

import secrets
import sys
import threading
from pathlib import Path

from helios import APP_ID
from helios.backend.process.snap_env import packaged_helper
from helios.desktop import MAC, WINDOWS

MCP_SERVER_NAME = "helios_browser"
#: An agent notes a check for the user with this tool. That needs no approval.
REPORT_TOOL = f"mcp__{MCP_SERVER_NAME}__goal_report_check"
OBJECT_PATH = "/" + APP_ID.replace(".", "/") + "/Browser"
INTERFACE = f"{APP_ID}.Browser"
INTERFACE_XML = f"""<node>
  <interface name="{INTERFACE}">
    <method name="Call">
      <arg type="s" name="tool" direction="in"/>
      <arg type="s" name="arguments" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
  </interface>
</node>"""

PACKAGED_LAUNCHER = Path("/usr/lib/helios/helios-browser-mcp")

INSTRUCTIONS = (
    "Helios provides fast in-app browser control, external Chromium/Brave CDP "
    "browser control, and opt-in OS desktop navigation with a visual phantom "
    "cursor so the user can follow every action. "
    "Use browser_open to show local files, HTML reports, localhost dev servers, "
    "or web pages in the Helios browser pane. Prefer browser_snapshot to get "
    "interactive element refs (e1, e2, ...) and coordinates in one fast call, "
    "then drive pages with browser_click, browser_type, browser_select, "
    "browser_hover, browser_scroll, browser_press_key, and browser_wait_for. "
    "Use browser_screenshot (optionally full_page or annotate=true for ref "
    "marks), browser_console, browser_network, and browser_close_tab to clean "
    "up temporary verification tabs. "
    "For external web browsers (Brave/Chrome/Chromium over local CDP), use "
    "external_browser_* tools. "
    + ("" if MAC or WINDOWS else "For native desktop apps (when enabled in "
       "Settings -> Tools -> Desktop OS navigation), use desktop_* tools. ")
    + "Files in your working folder and localhost are immediately available; "
    "remote sites, files outside the workspace, and desktop OS control ask "
    "the user for approval first. "
    "Within chat replies, Helios also natively renders inline local images "
    "(`![caption](path)`), `svg` illustrations, `mermaid` diagrams, `> [!NOTE]` "
    "callouts, `<details>` sections, clickable folder links, and fenced "
    "`helios-browser`, `helios-files`, `helios-chart`, `helios-metrics`, "
    "`helios-steps`, `helios-tabs`, `helios-actions`, `helios-html`, and "
    "`helios-card` blocks."
)

_TAB = {
    "type": "string",
    "description": "Tab id from browser_open or browser_tabs. Defaults to this chat's selected tab.",
}
_EXT_TAB = {
    "type": "string",
    "description": "External browser tab id from external_browser_status or external_browser_open. Defaults to the active page tab.",
}

READ_ONLY_TOOLS = frozenset({
    "browser_read",
    "browser_snapshot",
    "browser_screenshot",
    "browser_console",
    "browser_network",
    "browser_tabs",
    "external_browser_status",
    "external_browser_snapshot",
    "external_browser_screenshot",
    "desktop_windows",
    "desktop_inspect",
    "desktop_screenshot",
    "goal_report_check",  # changes nothing but Helios's own note for the user
})

TOOLS = [
    # ── In-app Helios Browser Pane ──────────────────────────────────────
    {
        "name": "browser_open",
        "description": "Open a page in the Helios browser pane and show it to the person. "
                       "Accepts a file path (relative to the project), localhost:PORT, or an http(s) URL. "
                       "Reports whether the page loaded, with a tab ID for retries. "
                       "The returned file URL can be linked from chat.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "File path, localhost:PORT or URL."},
                "new_tab": {"type": "boolean", "description": "Open in a new tab (default true)."},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "browser_navigate",
        "description": "Load a URL in an existing tab, or go back, forward or reload.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "url": {"type": "string"},
                "action": {"type": "string", "enum": ["back", "forward", "reload"]},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "browser_read",
        "description": "Return a tab's title, URL and visible text.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "max_chars": {"type": "integer", "minimum": 1, "maximum": 200000},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "browser_snapshot",
        "description": "Return a fast interactive DOM/accessibility snapshot with stable element refs "
                       "(e1, e2, ...), roles, accessible names, values, hrefs, and viewport coordinates "
                       "(pierces open Shadow DOM and same-origin iframes). Use these refs with "
                       "browser_click, browser_type, browser_select, browser_hover, and browser_scroll.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "max_elements": {"type": "integer", "minimum": 1, "maximum": 300},
                "include_text": {"type": "boolean", "description": "Also include a visible-text excerpt (default false)."},
                "annotate": {"type": "boolean", "description": "Paint Set-of-Mark ref badges on the page (default false)."},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "browser_screenshot",
        "description": "Return a PNG screenshot of what a tab currently shows. Optionally capture the full "
                       "document or overlay Set-of-Mark ref labels (e1, e2, ...).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "full_page": {"type": "boolean", "description": "Capture the full scrollable document instead of only the visible viewport."},
                "annotate": {"type": "boolean", "description": "Overlay element ref labels (e1, e2, ...) before capturing."},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "browser_click",
        "description": "Click an element in a tab (with animated phantom cursor feedback): by element ref "
                       "from browser_snapshot (e.g. 'e4'), CSS selector, visible text, or (x, y) viewport coordinates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "ref": {"type": "string", "description": "Element ref from browser_snapshot (e.g. 'e4')."},
                "selector": {"type": "string", "description": "CSS selector (pierces open Shadow DOM and same-origin iframes)."},
                "text": {"type": "string", "description": "Visible text of an interactive element."},
                "x": {"type": "number", "description": "Viewport X coordinate in CSS pixels."},
                "y": {"type": "number", "description": "Viewport Y coordinate in CSS pixels."},
                "button": {"type": "string", "enum": ["left", "middle", "right"], "description": "Mouse button (default left)."},
                "double_click": {"type": "boolean", "description": "Emit a double-click (default false)."},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "browser_hover",
        "description": "Move the phantom cursor over an element or viewport coordinate to reveal hover menus or tooltips.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "browser_type",
        "description": "Type into an input, textarea, contenteditable, or focused element (by ref or CSS selector), "
                       "optionally appending or submitting the form.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "ref": {"type": "string", "description": "Element ref from browser_snapshot."},
                "selector": {"type": "string", "description": "CSS selector; defaults to the focused element."},
                "text": {"type": "string"},
                "clear": {"type": "boolean", "description": "Replace existing text (default true)."},
                "submit": {"type": "boolean", "description": "Submit the form (or press Enter) afterwards."},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "browser_select",
        "description": "Select an option in a <select> dropdown by option value or visible label.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "value": {"type": "string", "description": "Option value attribute."},
                "label": {"type": "string", "description": "Visible option text."},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "browser_scroll",
        "description": "Scroll the page or a scrollable container by direction/amount, to top/bottom, or scroll a target ref/selector into view.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                "amount": {"type": "integer", "minimum": 1, "maximum": 10000},
                "to": {"type": "string", "enum": ["top", "bottom"]},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "browser_press_key",
        "description": "Send a keyboard key or shortcut (e.g. 'Enter', 'Escape', 'Tab', 'ArrowDown', 'Control+k') to the focused or targeted element.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "key": {"type": "string", "description": "Key name or modifier combo such as 'Enter', 'Escape', 'Control+k'."},
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "modifiers": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["key"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "browser_wait_for",
        "description": "Wait until a selector appears, text appears or disappears, or the URL matches a substring.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "text_gone": {"type": "string"},
                "url_contains": {"type": "string"},
                "timeout_ms": {"type": "integer", "minimum": 100, "maximum": 20000},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "browser_eval",
        "description": "Evaluate a bounded JavaScript expression in the tab and return its JSON-serializable value.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "expression": {"type": "string", "description": "JavaScript expression to evaluate."},
            },
            "required": ["expression"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "browser_console",
        "description": "Return the page's recent console messages and uncaught errors (newest last, up to 200).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "clear": {"type": "boolean", "description": "Empty the buffer after reading."},
                "include_network": {"type": "boolean", "description": "Also include recent fetch/XHR request entries."},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "browser_network",
        "description": "Return the page's recent fetch and XMLHttpRequest calls with HTTP status, duration, and errors (up to 100).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "clear": {"type": "boolean", "description": "Empty the network buffer after reading."},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "browser_tabs",
        "description": "List the open tabs in this chat's browser pane with their ids, titles and URLs.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "browser_select_tab",
        "description": "Switch the browser pane to a specific tab id.",
        "inputSchema": {
            "type": "object",
            "properties": {"tab": _TAB},
            "required": ["tab"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "browser_close_tab",
        "description": "Close a tab in this chat's browser pane (defaults to the selected tab).",
        "inputSchema": {
            "type": "object",
            "properties": {"tab": _TAB},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    # ── Fast External Web Browser Bridge (Brave / Chrome / Chromium CDP) ─
    {
        "name": "external_browser_status",
        "description": "Discover installed desktop web browsers (Brave/Chrome/Chromium/Firefox), active local CDP "
                       "debugging endpoints, and open tabs in any connected external browser.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "external_browser_open",
        "description": "Open a URL in a fast connected external browser (Brave/Chrome/Chromium over local CDP). "
                       "Can launch a dedicated CDP-enabled browser instance if none is running.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "new_tab": {"type": "boolean"},
                "browser": {"type": "string", "description": "Preferred browser name (e.g. 'brave', 'chrome', 'chromium')."},
                "launch_if_needed": {"type": "boolean", "description": "Launch a managed CDP browser if no CDP endpoint is active (default true)."},
                "headless": {"type": "boolean", "description": "Launch headless when starting a managed browser (default false)."},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "external_browser_snapshot",
        "description": "Return a fast interactive DOM/accessibility snapshot with @e element refs from an external browser tab.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _EXT_TAB,
                "max_elements": {"type": "integer", "minimum": 1, "maximum": 300},
                "include_text": {"type": "boolean"},
                "annotate": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "external_browser_click",
        "description": "Click an element in an external browser tab (with phantom cursor feedback) by ref, selector, text, or (x, y).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _EXT_TAB,
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "middle", "right"]},
                "double_click": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "external_browser_type",
        "description": "Type text into an element in an external browser tab by ref or selector.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _EXT_TAB,
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "clear": {"type": "boolean"},
                "submit": {"type": "boolean"},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "external_browser_screenshot",
        "description": "Capture a fast PNG screenshot from an external browser tab via CDP.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _EXT_TAB,
                "full_page": {"type": "boolean"},
                "annotate": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "external_browser_close_tab",
        "description": "Close an external browser tab by id (or the active tab).",
        "inputSchema": {
            "type": "object",
            "properties": {"tab": _EXT_TAB},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    # ── Opt-In Desktop OS Navigation (AT-SPI2 + Sanctioned Input) ───────
    {
        "name": "desktop_windows",
        "description": "List open desktop applications and windows with bounds (requires Desktop OS navigation enabled in Settings -> Tools).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "desktop_inspect",
        "description": "Inspect interactive accessibility elements (buttons, inputs, tabs, menus) of an open desktop app/window, returning refs (a1, a2, ...) and screen coordinates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Application name substring (e.g. 'Files', 'Brave', 'Settings')."},
                "title": {"type": "string", "description": "Window title substring."},
                "max_nodes": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "desktop_click",
        "description": "Click a desktop UI element by AT-SPI ref from desktop_inspect (e.g. 'a3') or screen coordinates (x, y), with visual phantom cursor feedback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "Element ref from desktop_inspect (e.g. 'a3')."},
                "x": {"type": "integer", "description": "Screen X coordinate in pixels."},
                "y": {"type": "integer", "description": "Screen Y coordinate in pixels."},
                "button": {"type": "string", "enum": ["left", "middle", "right"]},
                "double_click": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "desktop_type",
        "description": "Type text into a desktop UI element (by AT-SPI ref or currently focused desktop window) or press a key combo.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "Optional AT-SPI ref from desktop_inspect."},
                "text": {"type": "string", "description": "Text to type."},
                "key": {"type": "string", "description": "Optional key or shortcut to press (e.g. 'Return', 'Escape', 'ctrl+l')."},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "desktop_open_app",
        "description": "Launch or focus an installed desktop application by name or desktop ID (e.g. 'firefox', 'org.gnome.Nautilus').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Application name or .desktop ID."},
                "url_or_path": {"type": "string", "description": "Optional URL or file path argument."},
            },
            "required": ["app"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "desktop_screenshot",
        "description": "Capture a PNG screenshot of the desktop (or a specific screen region) when Desktop OS navigation is enabled.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "region": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "minItems": 4,
                    "maxItems": 4,
                    "description": "Optional [x, y, width, height] crop region.",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "goal_report_check",
        "description": (
            "Tell the user what you checked for one item of the goal's acceptance checklist. "
            "Helios shows it next to the item. Only the user accepts an item."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "item": {"type": "string", "description": "The item, word for word."},
                "functional_status": {
                    "type": "string",
                    "enum": ["verified", "failed", "blocked"],
                    "description": "What your check showed. verified: you saw it work.",
                },
                "visual_status": {
                    "type": "string",
                    "enum": ["candidate", "rejected", "not_applicable"],
                    "description": "If you looked at the result: candidate looks right, rejected looks wrong.",
                },
                "readiness_stage": {
                    "type": "string",
                    "enum": ["compiled", "fixture_verified", "installed_candidate", "loaded_normal_launcher"],
                    "description": (
                        "Where you checked: the build, tests, the installed version, "
                        "or that version running the way the user starts it."
                    ),
                },
                "note": {
                    "type": "string",
                    "maxLength": 400,
                    "description": "What you did and saw, in a sentence the user understands.",
                },
            },
            "required": ["item", "functional_status", "note"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
]
if MAC or WINDOWS:
    # Known gap: Helios drives other apps through Linux's accessibility bus only.
    TOOLS = [tool for tool in TOOLS if not tool["name"].startswith("desktop_")]

TOOL_NAMES = frozenset(tool["name"] for tool in TOOLS)

_bus_address = ""
# The scope is assigned by the window that starts the conversation.
_sessions: dict[str, tuple[str, str, object | None]] = {}
_MAX_SESSIONS = 256
_registry_lock = threading.Lock()


def publish(bus_address: str) -> None:
    """Called by the window once the pane's D-Bus object is registered."""
    global _bus_address
    with _registry_lock:
        _bus_address = bus_address or ""
        if not _bus_address:
            _sessions.clear()


def launcher_path() -> Path:
    """A source checkout's own launcher first, then the Snap or system package."""
    repo = Path(__file__).resolve().parents[3] / "scripts" / "helios-browser-mcp"
    if repo.is_file():
        return repo
    snap_launcher = packaged_helper("helios-browser-mcp")
    if snap_launcher is not None:
        return snap_launcher
    return PACKAGED_LAUNCHER


def server_entry(cwd: str, agent: str, *, scope: object | None = None) -> dict | None:
    """``{"command", "args"}`` for one provider session, or None if unavailable.

    Bind both the session's folder and its browser scope to the token. Tool
    callers cannot choose either by editing their arguments.
    """
    if MAC or WINDOWS:
        # This same Python; in the packaged app, Helios stands in for it.
        command, *args = sys.executable, "-m", "helios.browser_mcp"
    else:
        command, args = str(launcher_path()), []
        if not Path(command).is_file():
            return None
    with _registry_lock:
        if not _bus_address:
            return None
        # A leading letter: argparse reads a value that starts with "-" as an option.
        token = "t" + secrets.token_urlsafe(18)
        _sessions[token] = (cwd or "", agent, scope)
        while len(_sessions) > _MAX_SESSIONS:
            _sessions.pop(next(iter(_sessions)))
        return {"command": command, "args": [*args, "--bus", _bus_address, "--token", token]}


def revoke_entry(entry: dict) -> None:
    """Retire the registration for a server that has finished its turn."""
    with _registry_lock:
        _sessions.pop(entry["args"][-1], None)


def unregister_scope(scope: object) -> int:
    """Evict all issued tokens bound to ``scope`` when a session closes."""
    if scope is None:
        return 0
    with _registry_lock:
        stale = [tok for tok, (_cwd, _agent, sc) in _sessions.items() if sc is scope]
        for tok in stale:
            _sessions.pop(tok, None)
        return len(stale)


def session_for(token: object) -> tuple[str, str, object | None] | None:
    if not isinstance(token, str):
        return None
    with _registry_lock:
        return _sessions.get(token)
