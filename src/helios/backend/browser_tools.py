"""The agent-facing contract of the browser pane, GTK-free.

Every provider reaches the pane the same way: its CLI launches the
``helios-browser-mcp`` stdio server, which forwards each tool call over the
session bus to the Helios process that spawned the CLI. The window publishes
the bus address once its D-Bus object is registered; until then (no WebKit,
headless tests) :func:`server_entry` returns ``None`` and nothing is injected.
"""

from __future__ import annotations

import secrets
from pathlib import Path

from helios import APP_ID
from helios.backend.process.snap_env import packaged_helper

MCP_SERVER_NAME = "helios_browser"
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
    "Helios has a browser pane beside this chat. Use browser_open to show the "
    "person an HTML report, a local file or a dev server (a path, "
    "localhost:PORT or a URL) instead of only describing it. browser_read and "
    "browser_screenshot let you check what rendered; browser_click and "
    "browser_type drive the page and browser_console shows its console output "
    "and errors. Files in your working "
    "folder and localhost are yours to use; other sites and files ask the "
    "person first. Reference a report's assets by relative path inside the "
    "folder: absolute file paths do not load."
)

_TAB = {"type": "string", "description": "Tab id in this chat from browser_open or browser_tabs. Defaults to this chat’s selected tab."}

TOOLS = [
    {
        "name": "browser_open",
        "description": "Open a page in the Helios browser pane and show it to the person. "
                       "Accepts a file path (relative to the project), localhost:PORT, or an http(s) URL. "
                       "Returns once the page has loaded.",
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
        "name": "browser_screenshot",
        "description": "Return a PNG screenshot of what a tab currently shows.",
        "inputSchema": {"type": "object", "properties": {"tab": _TAB}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "browser_click",
        "description": "Click an element in a tab: by CSS selector, or the first link/button "
                       "whose visible text contains `text`. Returns the page afterwards.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "selector": {"type": "string", "description": "CSS selector."},
                "text": {"type": "string", "description": "Visible text of a link or button."},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "browser_type",
        "description": "Type into an input, textarea or editable element (by CSS selector, or "
                       "the focused element), replacing its value; optionally submit the form.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab": _TAB,
                "selector": {"type": "string", "description": "CSS selector; defaults to the focused element."},
                "text": {"type": "string"},
                "submit": {"type": "boolean", "description": "Submit the form (or press Enter) afterwards."},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "browser_console",
        "description": "Return the page's recent console messages and uncaught errors "
                       "(newest last, up to 200).",
        "inputSchema": {
            "type": "object",
            "properties": {"tab": _TAB, "clear": {"type": "boolean", "description": "Empty the buffer after reading."}},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "browser_tabs",
        "description": "List the open tabs with their ids, titles and URLs.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    },
]
TOOL_NAMES = frozenset(tool["name"] for tool in TOOLS)

_bus_address = ""
# The scope is assigned by the window that starts the conversation.
_sessions: dict[str, tuple[str, str, object | None]] = {}


def publish(bus_address: str) -> None:
    """Called by the window once the pane's D-Bus object is registered."""
    global _bus_address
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
    launcher = launcher_path()
    if not _bus_address or not launcher.is_file():
        return None
    token = secrets.token_urlsafe(18)
    _sessions[token] = (cwd or "", agent, scope)
    return {"command": str(launcher), "args": ["--bus", _bus_address, "--token", token]}


def session_for(token: object) -> tuple[str, str, object | None] | None:
    return _sessions.get(token) if isinstance(token, str) else None
