"""Tabbed WebKit browser pane that agents open reports and dev servers in.

The person browses it like any browser (tabs, back/forward/reload, an address
bar that also takes file paths and ``localhost:PORT``). Agents reach it through
``helios-browser-mcp`` → D-Bus → :meth:`BrowserPane.handle_call`. Reading or
screenshotting a non-local page asks the person first, per host, because the
pane keeps its own sign-ins and a remote page may show their data.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import stat
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit
from typing import Callable
from uuid import uuid4

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk  # noqa: E402

from helios import paths  # noqa: E402
from helios.backend import browser_scripts, browser_target, browser_tools, ui_state  # noqa: E402
from helios.backend.browser_target import (  # noqa: E402
    TargetError,
    consent_scope,
    is_web_scope,
    preview_url,
)
from helios.backend.media import media_path  # noqa: E402
from helios.backend.transcript import ImageRef  # noqa: E402
from helios.desktop import MAC, WINDOWS, keys, opened_path  # noqa: E402
from helios.log import get_logger  # noqa: E402
from helios.webkit import load as _load_webkit  # noqa: E402

_log = get_logger("browser")

MISSING_ENGINE = (
    "The browser pane needs Microsoft's WebView2 Runtime. Install it and restart Helios." if WINDOWS
    else "The browser pane could not start." if MAC
    else "The browser pane needs gir1.2-webkit-6.0. Install it and restart Helios."
)
ALLOWED_HOSTS_KEY = "browser_allowed_hosts"
_LOAD_TIMEOUT_MS = 20_000
# Below the MCP server's own timeout, so a wedged page still gets an answer.
_CALL_DEADLINE_MS = 30_000
# OpenRouter's in-process MCP client caps a message at 1 MiB of JSON.
_MAX_PNG_BYTES = 600_000
# Leave time for one page operation (up to 30 seconds) within the MCP deadline.
_CONSENT_DEADLINE_MS = 140_000
_MAX_FILE_BYTES = 64 * 1024 * 1024
_DEFAULT_READ_CHARS = 20_000
# Fast settlement window for DOM interactions (replaces the old 500ms blind sleep).
_INTERACTION_SETTLE_MS = 90
_PHANTOM_SETTLE_MS = 150

_READ_SCRIPT = browser_scripts.read_script()
_CONSOLE_CAPTURE = browser_scripts.CONSOLE_AND_NETWORK_CAPTURE

Reply = Callable[[dict], None]


@dataclass
class _Navigation:
    """The current request, from the initiating action through WebKit signals."""

    target: str
    status: str = "loading"
    error: str = ""
    response_error: str = ""
    timer: int = 0
    started: bool = False
    committed: bool = False
    same_document: bool = False
    waiters: list[Callable[[_Navigation], None]] = field(default_factory=list)

    @property
    def pending(self) -> bool:
        return self.status in {"loading", "still loading"}


def launch_external(parent: Gtk.Window, url: str, on_error: Callable[[str], None]) -> None:
    try:
        uri = browser_target.external_uri(browser_target.resolve(browser_target.delocalize(url)))
    except TargetError as exc:
        on_error(str(exc))
        return
    if uri is None:
        on_error("No external preview is available for this file.")
        return
    launcher = Gtk.UriLauncher.new(uri)

    def finished(source, result) -> None:
        try:
            source.launch_finish(result)
        except GLib.Error as exc:
            if not exc.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                on_error(f"Could not open the preview: {exc.message}")

    launcher.launch(parent, None, finished)


def _once(reply: Reply) -> Reply:
    sent: list[bool] = []

    def once(result: dict) -> None:
        if not sent:
            sent.append(True)
            reply(result)

    return once


def _guarded(reply: Reply, fn: Callable, *args) -> None:
    """Run a deferred step; any exception still answers the agent."""
    try:
        fn(*args)
    except Exception as exc:
        _log.exception("browser tool step failed")
        reply({"ok": False, "error": str(exc)})


def _deadline(reply: Reply) -> Callable[[], None]:
    """Arm a bounded call deadline and return an idempotent cancel closure."""
    timer_id = [0]

    def expire() -> bool:
        timer_id[0] = 0
        reply({"ok": False, "error": "The page did not answer in time."})
        return False

    def cancel() -> None:
        tid = timer_id[0]
        if tid:
            timer_id[0] = 0
            try:
                GLib.source_remove(tid)
            except Exception:
                pass

    timer_id[0] = GLib.timeout_add(_CALL_DEADLINE_MS, expire)
    return cancel


def _phantom_enabled() -> bool:
    return bool(ui_state.store().get(ui_state.BROWSER_PHANTOM_CURSOR_KEY, True))


def _serve_project_file(request) -> None:
    """``helios-file://<root>/<path>``: only files still inside that root.

    The check runs on the file actually opened, not on the path asked for, so a
    symlink swapped between check and open cannot point it elsewhere. A root
    is served only to the tab showing it: another chat's page that learned the
    key cannot frame or script that project's files.
    """
    key = urlsplit(request.get_uri()).hostname or ""
    root = browser_target.root_for(key)
    view = request.get_web_view()
    fd = -1
    try:
        if root is None or view is None or urlsplit(view.get_uri() or "").hostname != key:
            raise PermissionError("not this tab's project")
        name = unquote(request.get_path()).lstrip("/")
        if WINDOWS and ("\\" in name or ":" in name):
            raise PermissionError("not a name in the project")  # another drive or computer
        fd = os.open(os.path.join(root, name),
                     os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0))
        real = opened_path(fd)
        if not browser_target.within(real, root) or not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PermissionError("outside the project")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(_MAX_FILE_BYTES + 1)
        if len(data) > _MAX_FILE_BYTES:
            raise PermissionError("too large to show")
    except (OSError, ValueError) as exc:  # ValueError: a NUL in the path
        request.finish_error(GLib.Error.new_literal(
            Gio.io_error_quark(), f"Not served: {getattr(exc, 'strerror', None) or exc}",
            int(Gio.IOErrorEnum.PERMISSION_DENIED)))
        return
    finally:
        if fd >= 0:
            os.close(fd)
    request.finish(Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data)), len(data), _mime(real, data))


def _mime(path: str, data: bytes) -> str:
    """WebKit refuses to show octet-stream, which is what logs, READMEs and
    most source files guess as; readable text is shown as text."""
    guess = _TYPES.guess_type(path)[0] or ""
    if guess.startswith(("text/", "image/", "audio/", "video/", "font/")) or guess in _SHOWN_TYPES:
        return guess
    head = data[:8192]
    if b"\0" not in head:
        try:
            head.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.start < len(head) - 4:  # not merely a character cut at 8 KiB
                return guess or "application/octet-stream"
        return "text/plain; charset=utf-8"
    return guess or "application/octet-stream"


# On a Mac and on Windows, other programs can change what the shared table says.
_TYPES = mimetypes.MimeTypes() if MAC or WINDOWS else mimetypes

_SHOWN_TYPES = frozenset({
    "application/pdf", "application/json", "application/xml", "application/javascript",
    "application/xhtml+xml", "application/wasm",
})


def _always_allowed() -> set[str]:
    return set(ui_state.store().get(ALLOWED_HOSTS_KEY, []) or [])


def _bounded_png(png: bytes) -> bytes:
    """Halve a large screenshot until it fits every provider's message limit."""
    if len(png) <= _MAX_PNG_BYTES:
        return png
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    loader = GdkPixbuf.PixbufLoader.new_with_type("png")
    loader.write(png)
    loader.close()
    image = loader.get_pixbuf()
    while len(png) > _MAX_PNG_BYTES and max(image.get_width(), image.get_height()) > 200:
        image = image.scale_simple(image.get_width() // 2, image.get_height() // 2,
                                   GdkPixbuf.InterpType.BILINEAR)
        png = image.save_to_bufferv("png", [], [])[1]
    return png


class _BrowserEngine:
    def __init__(self, webkit=None) -> None:
        self.webkit = webkit or _load_webkit()
        if self.webkit is None:
            return
        # Keep Python's URI handler on a window-owned context. Reuse the
        # network session so every pane uses the same Helios browser profile.
        self.context = self.webkit.WebContext.new()
        from helios.backend.process.snap_env import webkit_sandbox_paths

        if hasattr(self.context, "add_path_to_sandbox"):
            for sandbox_path in webkit_sandbox_paths():
                self.context.add_path_to_sandbox(sandbox_path, True)
        self.context.register_uri_scheme(browser_target.SCHEME, _serve_project_file)
        state = paths.state_dir() / "browser"
        self.session = self.webkit.NetworkSession.new(str(state / "data"), str(state / "cache"))
        # Local reports and servers cannot use embedded sites to send the
        # person's third-party sign-ins.
        self.session.set_itp_enabled(True)


class SessionBrowser(Gtk.Stack):
    """Keep a chat's tabs, selection and pane visibility beside that chat."""

    # Cap inactive background panes so WebKitWebProcesses cannot grow unbounded.
    _MAX_HIDDEN_PANES = 4

    def __init__(
        self, *, on_shown: Callable[[bool], None], attach: Callable[[str], None],
        cwd: Callable[[], str],
    ) -> None:
        super().__init__()
        self._webkit = _load_webkit()
        self.available = self._webkit is not None
        self._engine: _BrowserEngine | None = None
        self._on_shown = on_shown
        self._attach = attach
        self._cwd = cwd
        self.scope = object()
        self.session_id = ""
        self.work_id = ""
        self._origin = ""
        self._panes: dict[object, BrowserPane] = {}
        self._pane_order: list[object] = []
        self._scope_cwds: dict[object, str] = {}
        self._shown: set[object] = set()
        self._scopes: dict[tuple[str, str], object] = {}

    def _keys(
        self, session_id: str = "", *, origin: str = "", work_id: str = "",
    ) -> list[tuple[str, str]]:
        if origin:
            return [(origin, session_id)] if session_id else []
        keys: list[tuple[str, str]] = []
        if work_id:
            keys.append(("work", work_id))
        if session_id:
            keys.append(("", session_id))
        return keys

    def scope_for(
        self, session_id: str = "", *, origin: str = "", work_id: str = "",
    ) -> object:
        keys = self._keys(session_id, origin=origin, work_id=work_id)
        if not keys:
            return object()
        existing = [self._scopes[key] for key in keys if key in self._scopes]
        scope = next(
            (candidate for candidate in existing if candidate in self._panes),
            existing[0] if existing else object(),
        )
        for key in keys:
            self._scopes[key] = scope
        return scope

    def matches_target(
        self, session_id: str = "", *, origin: str = "", work_id: str = "",
    ) -> bool:
        if self._origin != origin:
            return False
        if origin:
            return self.session_id == session_id
        if work_id and self.work_id:
            return self.work_id == work_id
        if work_id and self._scopes.get(("work", work_id)) is self.scope:
            return True
        if session_id:
            return (
                self.session_id == session_id
                or self._scopes.get(("", session_id)) is self.scope
            )
        return not self.session_id and not self.work_id

    def select_session(
        self, session_id: str = "", *, origin: str = "", work_id: str = "",
    ) -> None:
        self.scope = self.scope_for(session_id, origin=origin, work_id=work_id)
        self.session_id = session_id
        self.work_id = "" if origin else work_id
        self._origin = origin
        pane = self._panes.get(self.scope)
        if pane is not None:
            self._touch_pane(self.scope)
            self.set_visible_child(pane)
        self._evict_excess_hidden_panes()
        self._on_shown(self.scope in self._shown)

    def bind_work(self, work_id: str) -> None:
        if not work_id or self._origin:
            return
        existing = self._scopes.get(("work", work_id))
        if existing is None:
            self._scopes[("work", work_id)] = self.scope
            if self.session_id:
                self._scopes[("", self.session_id)] = self.scope
            self.work_id = work_id
        elif existing is self.scope:
            self.work_id = work_id

    def bind_session(
        self, session_id: str, scope: object, *, work_id: str = "",
    ) -> None:
        if session_id:
            self._scopes[("", session_id)] = scope
        if work_id:
            self._scopes[("work", work_id)] = scope
        if self.scope is scope:
            if session_id:
                self.session_id = session_id
            if work_id and not self._origin:
                self.work_id = work_id
        elif not self._origin and (
            (session_id and self.session_id == session_id)
            or (work_id and self.work_id == work_id)
        ):
            self.select_session(
                session_id or self.session_id,
                work_id=work_id or self.work_id,
            )

    def set_shown(self, shown: bool) -> None:
        if shown:
            self._shown.add(self.scope)
            self.set_visible_child(self._pane_for(self.scope, self._cwd()))
        else:
            self._shown.discard(self.scope)
        self.set_visible(shown)

    def open(self, url: str, **kwargs):
        pane = self._pane_for(self.scope, self._cwd())
        self.set_visible_child(pane)
        return pane.open(url, **kwargs)

    def resolve_target(self, target: str) -> str:
        return preview_url(target, self._cwd())

    def handle_call(self, scope: object, tool: str, args: dict, reply: Reply) -> None:
        if self.available and tool == "browser_tabs" and scope not in self._panes:
            reply({"ok": True, "tabs": []})
            return
        self._pane_for(scope, args["_cwd"]).handle_call(tool, args, reply)

    def _pane_for(self, scope: object, cwd: str) -> BrowserPane:
        if cwd:
            self._scope_cwds[scope] = cwd
        pane = self._panes.get(scope)
        if pane is None:
            if self._engine is None:
                self._engine = _BrowserEngine(self._webkit)
            pane = BrowserPane(
                on_reveal=lambda: self._reveal(scope),
                on_close=lambda: self._on_shown(False) if scope is self.scope else None,
                cwd=lambda: (
                    (self._cwd() if scope is self.scope else "")
                    or self._scope_cwds.get(scope, "")
                ),
                is_current=lambda: scope is self.scope,
                engine=self._engine,
            )
            if pane.available:
                pane.connect(
                    "attach", lambda _pane, path: self._attach(path) if scope is self.scope else None,
                )
            self.add_child(pane)
            self._panes[scope] = pane
        self._touch_pane(scope)
        self._evict_excess_hidden_panes()
        return pane

    def _touch_pane(self, scope: object) -> None:
        if scope in self._pane_order:
            self._pane_order.remove(scope)
        self._pane_order.append(scope)

    def _destroy_pane(self, scope: object) -> bool:
        pane = self._panes.pop(scope, None)
        if scope in self._pane_order:
            self._pane_order.remove(scope)
        self._shown.discard(scope)
        if pane is None:
            return False
        try:
            pane.close_all_tabs()
        except Exception:
            _log.exception("failed closing tabs for evicted browser pane")
        try:
            self.remove(pane)
        except Exception:
            pass
        return True

    def _evict_excess_hidden_panes(self) -> int:
        cap = max(0, int(self._MAX_HIDDEN_PANES))
        evictable = [
            scope
            for scope in self._pane_order
            if scope is not self.scope
            and scope in self._panes
            and not self._panes[scope].has_pending_waiters
        ]
        evicted = 0
        while len(evictable) > cap:
            victim = evictable.pop(0)
            if self._destroy_pane(victim):
                evicted += 1
        return evicted

    def close_session(self, session_id: str = "", *, origin: str = "", work_id: str = "") -> bool:
        """Tear down any WebKit pane owned by an archived or deleted session."""
        keys = self._keys(session_id, origin=origin, work_id=work_id)
        targets: list[object] = []
        for key in keys:
            scope = self._scopes.pop(key, None)
            if scope is not None and scope not in targets:
                targets.append(scope)
        if not targets:
            return False
        # Also drop any remaining alias keys pointing at the retired scopes.
        target_set = set(targets)
        for key in [k for k, sc in self._scopes.items() if sc in target_set]:
            self._scopes.pop(key, None)
        closed = False
        for scope in targets:
            browser_tools.unregister_scope(scope)
            self._scope_cwds.pop(scope, None)
            if self._destroy_pane(scope):
                closed = True
            if scope is self.scope:
                self.scope = object()
                self.session_id = ""
                self.work_id = ""
                self._origin = ""
                self._on_shown(False)
        return closed

    def shutdown(self) -> None:
        """Terminate all WebKit tabs cleanly on application close."""
        for scope in list(self._panes):
            self._destroy_pane(scope)
        self._scopes.clear()
        self._scope_cwds.clear()

    def _reveal(self, scope: object) -> None:
        self._shown.add(scope)
        if scope is self.scope:
            self._on_shown(True)


class BrowserPane(Gtk.Box):
    __gsignals__ = {
        # A screenshot of the selected tab, saved as a file, for the composer.
        "attach": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(
        self,
        *,
        on_reveal: Callable[[], None],
        on_close: Callable[[], None],
        cwd: Callable[[], str],
        is_current: Callable[[], bool] = lambda: True,
        engine: _BrowserEngine | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("helios-browser-pane")
        self._on_reveal = on_reveal
        self._cwd = cwd
        self._is_current = is_current
        self._views: dict[str, object] = {}
        self._active_calls = 0
        self._agent_paused = False
        self._hud_hide_timer = 0
        engine = engine or _BrowserEngine()
        self._webkit = engine.webkit
        self.available = self._webkit is not None
        if not self.available:
            page = Adw.StatusPage(
                icon_name="web-browser-symbolic",
                title="Browser unavailable",
                description=MISSING_ENGINE,
            )
            page.set_vexpand(True)
            self.append(page)
            return

        self._context = engine.context
        self._session = engine.session

        bar = Gtk.Box(spacing=4)
        bar.add_css_class("toolbar")
        self._back = self._button(bar, "go-previous-symbolic", "Back", lambda: self._go("back"))
        self._forward = self._button(bar, "go-next-symbolic", "Forward", lambda: self._go("forward"))
        self._reload = self._button(bar, "view-refresh-symbolic", "Reload", lambda: self._go("reload"))
        self._address = Gtk.Entry(hexpand=True, placeholder_text="File path, localhost:PORT or URL")
        self._address.set_width_chars(1)
        self._address.update_property([Gtk.AccessibleProperty.LABEL], ["Address"])
        self._address.connect("activate", self._on_address_activate)
        bar.append(self._address)
        self._button(bar, "tab-new-symbolic", "New tab", self._new_blank_tab)
        self._button(bar, "camera-photo-symbolic", "Add a screenshot of this page to the chat", self._attach_snapshot)
        self._external = self._button(bar, "external-link-symbolic", "Open in your browser", self._open_external)
        self._button(bar, "window-close-symbolic", f"Hide browser ({keys('Ctrl+Shift+B')})", on_close)
        self.append(bar)

        self._banner = Adw.Banner(button_label="Retry")
        self._banner.set_use_markup(False)
        self._banner.connect("button-clicked", lambda *_: self._go("reload"))
        self.append(self._banner)

        self._tab_view = Adw.TabView()
        self._tab_view.connect("notify::selected-page", lambda *_: self._sync_toolbar())
        self._tab_view.connect("page-detached", self._on_page_detached)
        tab_bar = Adw.TabBar(view=self._tab_view, autohide=True)
        self.append(tab_bar)

        self._stack = Gtk.Stack(vexpand=True)
        self._stack.add_named(
            Adw.StatusPage(
                icon_name="web-browser-symbolic",
                title="Browser",
                description="Agents open reports, local files and dev servers here. "
                            "Type a path or URL above to open one yourself.",
            ),
            "empty",
        )
        self._stack.add_named(self._tab_view, "tabs")

        # Floating top-right Agent Control HUD shown while an agent actively
        # drives the pane (with a Pause / Take over button for the user).
        self._view_overlay = Gtk.Overlay()
        self._view_overlay.set_vexpand(True)
        self._view_overlay.set_child(self._stack)

        self._agent_hud = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._agent_hud.add_css_class("helios-agent-hud")
        self._agent_hud.set_halign(Gtk.Align.END)
        self._agent_hud.set_valign(Gtk.Align.START)
        self._agent_hud.set_margin_top(10)
        self._agent_hud.set_margin_end(12)
        self._agent_hud.set_visible(False)

        hud_dot = Gtk.Box()
        hud_dot.add_css_class("helios-agent-hud-dot")
        hud_dot.set_size_request(8, 8)
        hud_dot.set_valign(Gtk.Align.CENTER)
        self._agent_hud.append(hud_dot)

        self._agent_hud_label = Gtk.Label(label="Agent active")
        self._agent_hud_label.add_css_class("caption-heading")
        self._agent_hud_label.set_valign(Gtk.Align.CENTER)
        self._agent_hud.append(self._agent_hud_label)

        self._agent_pause_btn = Gtk.ToggleButton(label="Pause")
        self._agent_pause_btn.add_css_class("flat")
        self._agent_pause_btn.add_css_class("caption")
        self._agent_pause_btn.set_valign(Gtk.Align.CENTER)
        self._agent_pause_btn.set_tooltip_text("Pause agent browser actions so you can take over")
        self._agent_pause_btn.connect("toggled", self._on_agent_pause_toggled)
        self._agent_hud.append(self._agent_pause_btn)

        if MAC or WINDOWS:
            self.append(self._agent_hud)  # GTK cannot draw above a native web view
        else:
            self._view_overlay.add_overlay(self._agent_hud)
        self.append(self._view_overlay)
        self._sync_toolbar()

    # ── public ──────────────────────────────────────────────────────────

    @property
    def has_pending_waiters(self) -> bool:
        return self._active_calls > 0

    def _on_agent_pause_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._agent_paused = btn.get_active()
        btn.set_label("Resume" if self._agent_paused else "Pause")
        if self._agent_paused:
            self._agent_hud_label.set_label("Agent paused — you have control")
            self._agent_hud.set_visible(True)
        elif self._active_calls == 0:
            self._agent_hud.set_visible(False)
            self.remove_css_class("helios-browser-agent-active")

    def _begin_agent_activity(self, summary: str) -> None:
        self._active_calls += 1
        if self._hud_hide_timer:
            try:
                GLib.source_remove(self._hud_hide_timer)
            except Exception:
                pass
            self._hud_hide_timer = 0
        if hasattr(self, "_agent_hud"):
            self._agent_hud_label.set_label(summary)
            self._agent_hud.set_visible(True)
            self.add_css_class("helios-browser-agent-active")

    def _end_agent_activity(self) -> None:
        self._active_calls = max(0, self._active_calls - 1)
        if self._active_calls > 0 or self._agent_paused:
            return
        if self._hud_hide_timer:
            try:
                GLib.source_remove(self._hud_hide_timer)
            except Exception:
                pass

        def hide() -> bool:
            self._hud_hide_timer = 0
            if self._active_calls == 0 and not self._agent_paused and hasattr(self, "_agent_hud"):
                self._agent_hud.set_visible(False)
                self.remove_css_class("helios-browser-agent-active")
            return False

        self._hud_hide_timer = GLib.timeout_add(1600, hide)

    def close_all_tabs(self) -> None:
        """Release the tabs so WebKit can retire their unused processes."""
        if not self.available:
            return
        for view in list(self._views.values()):
            self._tab_view.close_page(self._tab_view.get_page(view))
        if self._hud_hide_timer:
            GLib.source_remove(self._hud_hide_timer)
            self._hud_hide_timer = 0

    def open(self, url: str, *, new_tab: bool = True, reuse: bool = False,
             grant: str | None = None, on_loaded: Callable | None = None):
        """Load ``url`` and select its tab; answer once that navigation settles."""
        view = self._selected_view()
        match = None
        if reuse:
            match = next((tab for tab in self._views.values() if self._tab_uri(tab) == url), None)
        if match is not None:
            view = match
        elif new_tab or view is None:
            view = self._add_tab(self._new_view())
        self._tab_view.set_selected_page(self._tab_view.get_page(view))
        self._on_reveal()
        view._helios_grant = grant
        settled = (lambda nav: on_loaded(view, nav)) if on_loaded else None
        start = self._reload_page(view, url) if match is not None else lambda: view.load_uri(url)
        self._load(view, url, start, settled)
        return view

    def _attach_snapshot(self) -> None:
        view = self._selected_view()
        if view is None:
            return

        def finished(source, result) -> None:
            try:
                png = source.get_snapshot_finish(result).save_to_png_bytes().get_data()
            except GLib.Error:
                return
            path = media_path(ImageRef("image/png", data=base64.b64encode(png).decode("ascii")))
            if path is not None:
                self.emit("attach", str(path))

        view.get_snapshot(self._webkit.SnapshotRegion.VISIBLE, self._webkit.SnapshotOptions.NONE, None, finished)

    def handle_call(self, tool: str, args: dict, reply: Reply) -> None:
        """One agent tool call. Always replies exactly once."""
        if not self.available:
            _once(reply)({"ok": False, "error": MISSING_ENGINE})
            return
        if self._agent_paused and tool not in {"browser_tabs", "browser_read", "browser_console", "browser_network"}:
            _once(reply)({"ok": False, "error": "Agent browser control is paused by the user. Resume in the browser pane HUD to continue."})
            return
        handler = getattr(self, f"_tool_{tool.removeprefix('browser_')}", None)
        if handler is None:
            _once(reply)({"ok": False, "error": f"Unknown browser tool: {tool}"})
            return
        verb = tool.removeprefix("browser_").replace("_", " ").capitalize()
        self._begin_agent_activity(f"Agent · {verb}")
        def wrapped_reply(result: dict) -> None:
            self._end_agent_activity()
            reply(result)

        once = _once(wrapped_reply)
        _guarded(once, handler, args, once)

    # ── agent tools ─────────────────────────────────────────────────────

    def _tool_open(self, args: dict, reply: Reply) -> None:
        if not args.get("url"):
            # Claude defers MCP schemas, so a first call may guess the name.
            reply({"ok": False, "error": 'browser_open needs "url": a file path, localhost:PORT or URL.'})
            return
        cwd = self._call_cwd(args)
        try:
            url = preview_url(str(args["url"]), cwd)
        except TargetError as exc:
            reply({"ok": False, "error": str(exc)})
            return

        def go() -> None:
            self.open(url, new_tab=args.get("new_tab", True) is not False, grant=scope,
                      on_loaded=lambda view, nav: reply(self._describe(view, cwd, nav)))

        scope = consent_scope(url, cwd)
        self._consent(scope, args, "open", go, reply)

    def _tool_navigate(self, args: dict, reply: Reply) -> None:
        view = self._view_for(args, reply)
        if view is None:
            return
        cwd = self._call_cwd(args)
        action, target = args.get("action"), args.get("url")
        done = lambda nav: reply(self._describe(view, cwd, nav))  # noqa: E731
        history = view.get_back_forward_list()
        if target:
            try:
                url = preview_url(str(target), cwd)
            except TargetError as exc:
                reply({"ok": False, "error": str(exc)})
                return
            start = lambda: view.load_uri(url)  # noqa: E731
        elif action == "back" and view.can_go_back():
            url, start = history.get_back_item().get_uri(), view.go_back
        elif action == "forward" and view.can_go_forward():
            url, start = history.get_forward_item().get_uri(), view.go_forward
        elif action == "reload" and (url := self._tab_uri(view)):
            start = self._reload_page(view, url)
        else:
            reply({"ok": False, "error": "Give a url, or an action this tab can take (back, forward, reload)."})
            return
        scope = consent_scope(url, cwd)

        def go() -> None:
            if self._alive(view, reply):
                view._helios_grant = scope
                self._load(view, url, start, done)

        if scope and scope == getattr(view, "_helios_grant", None):
            go()
        else:
            self._consent(scope, args, "open", go, reply)

    def _tool_read(self, args: dict, reply: Reply) -> None:
        view = self._view_for(args, reply)
        if view is None:
            return
        cwd = self._call_cwd(args)
        limit = args.get("max_chars")
        limit = limit if isinstance(limit, int) and limit > 0 else _DEFAULT_READ_CHARS
        cancel_deadline: list[Callable[[], None]] = []

        def finished(source, result) -> None:
            if cancel_deadline:
                cancel_deadline[0]()
            try:
                page = json.loads(source.evaluate_javascript_finish(result).to_string())
            except Exception as exc:
                reply({"ok": False, "error": f"Could not read the page: {exc}"})
                return
            if not self._shareable(view, str(page.get("url") or ""), cwd):
                reply({"ok": False, "error": "The page changed while it was being read; try again."})
                return
            text = str(page.get("text") or "")
            reply({"ok": True, "tab": view._helios_tab_id, "title": page.get("title") or "",
                   "url": browser_target.delocalize(str(page.get("url") or "")),
                   "text": text[:limit], "truncated": len(text) > limit})

        def run() -> None:
            if self._alive(view, reply):
                cancel_deadline.append(_deadline(reply))
                view.evaluate_javascript(_READ_SCRIPT, -1, "helios", None, None, finished)

        self._consent_for_view(view, args, "read", run, reply)

    def _tool_snapshot(self, args: dict, reply: Reply) -> None:
        max_el = args.get("max_elements")
        max_el = max_el if isinstance(max_el, int) and 1 <= max_el <= 300 else 120
        script = browser_scripts.snapshot_script(
            max_elements=max_el,
            include_text=bool(args.get("include_text")),
            annotate=bool(args.get("annotate")),
        )
        self._run_page_script(args, reply, "read", script, "helios")

    def _tool_screenshot(self, args: dict, reply: Reply) -> None:
        view = self._view_for(args, reply)
        if view is None:
            return
        cwd = self._call_cwd(args)
        WebKit = self._webkit
        full_page = bool(args.get("full_page"))
        annotate = bool(args.get("annotate"))
        shown: list[str] = []
        cancel_deadline: list[Callable[[], None]] = []

        def _cleanup_marks() -> None:
            if annotate and self._views.get(getattr(view, "_helios_tab_id", "")) is view:
                try:
                    view.evaluate_javascript(browser_scripts.clear_marks_script(), -1, "helios", None, None, None)
                except Exception:
                    pass

        def finished(source, result) -> None:
            if cancel_deadline:
                cancel_deadline[0]()
            try:
                raw_png = source.get_snapshot_finish(result).save_to_png_bytes().get_data()
            except Exception as exc:
                _cleanup_marks()
                reply({"ok": False, "error": f"Could not capture the page: {exc}"})
                return
            _cleanup_marks()
            if (view.get_uri() or "") != shown[0]:
                reply({"ok": False, "error": "The page changed during the screenshot; try again."})
                return
            desc = self._describe(view, cwd)
            if len(raw_png) <= _MAX_PNG_BYTES:
                reply({**desc, "png_base64": base64.b64encode(raw_png).decode()})
                return

            # Downscale large PNGs off the GTK main thread so the UI never freezes.
            def downscale() -> None:
                try:
                    bounded = _bounded_png(raw_png)
                    b64 = base64.b64encode(bounded).decode()
                    GLib.idle_add(lambda: (reply({**desc, "png_base64": b64}), False)[1])
                except Exception as exc:
                    msg = f"Could not scale screenshot: {exc}"
                    GLib.idle_add(lambda: (reply({"ok": False, "error": msg}), False)[1])

            threading.Thread(target=downscale, daemon=True, name="helios-png-scale").start()

        def snap() -> bool:
            if not self._is_current():
                if cancel_deadline:
                    cancel_deadline[0]()
                reply({"ok": False, "error": "Switch to the chat that owns this tab to capture it."})
                return False
            if self._alive(view, reply) and self._shareable(view, view.get_uri() or "", cwd, reply):
                shown.append(view.get_uri() or "")
                region = (
                    WebKit.SnapshotRegion.FULL_DOCUMENT
                    if full_page else WebKit.SnapshotRegion.VISIBLE
                )
                view.get_snapshot(region, WebKit.SnapshotOptions.NONE, None, finished)
            return False

        def capture() -> None:
            if not self._is_current():
                reply({"ok": False, "error": "Switch to the chat that owns this tab to capture it."})
                return
            if not self._alive(view, reply):
                return
            # Only a mapped view paints, so show the pane and this tab first.
            self._on_reveal()
            self._tab_view.set_selected_page(self._tab_view.get_page(view))
            cancel_deadline.append(_deadline(reply))
            if annotate:
                view.evaluate_javascript(
                    browser_scripts.snapshot_script(max_elements=80, annotate=True),
                    -1, "helios", None, None,
                    lambda *_a: GLib.timeout_add(90, lambda: _guarded(reply, snap) or False),
                )
            else:
                GLib.timeout_add(120, lambda: _guarded(reply, snap) or False)

        self._consent_for_view(view, args, "see", capture, reply)

    def _run_page_script(self, args: dict, reply: Reply, verb: str, script: str,
                         world: str | None, after_ms: int = 0,
                         watch_nav: bool = False) -> None:
        """Run ``script`` (which returns JSON) in a tab after consent; reply
        with its result merged into the page description."""
        view = self._view_for(args, reply)
        if view is None:
            return
        cwd = self._call_cwd(args)
        cancel_deadline: list[Callable[[], None]] = []

        def finished(source, result) -> None:
            if cancel_deadline:
                cancel_deadline[0]()
            try:
                outcome = json.loads(source.evaluate_javascript_finish(result).to_string())
            except Exception as exc:
                reply({"ok": False, "error": f"The page did not answer: {exc}"})
                return
            if not isinstance(outcome, dict) or outcome.get("ok") is False:
                reply(outcome if isinstance(outcome, dict) else {"ok": False, "error": "Unexpected page result."})
                return
            dialogs = getattr(view, "_helios_dialogs", None)
            if dialogs:
                outcome["dialogs"] = list(dialogs)
                dialogs.clear()

            def answer() -> bool:
                if not self._alive(view, reply):
                    return False
                nav = view._helios_navigation
                if watch_nav and nav.status == "loading":
                    # Click/submit started a navigation — wait for load finish
                    # instead of returning half-loaded state.
                    nav.waiters.append(
                        lambda settled: reply({**outcome, **self._describe(view, cwd, settled)}),
                    )
                    return False
                reply({**outcome, **self._describe(view, cwd)})
                return False

            GLib.timeout_add(after_ms, answer) if after_ms else answer()

        def run() -> None:
            if self._alive(view, reply):
                cancel_deadline.append(_deadline(reply))
                view.evaluate_javascript(script, -1, world, None, None, finished)

        self._consent_for_view(view, args, verb, run, reply)

    def _tool_click(self, args: dict, reply: Reply) -> None:
        ref = str(args.get("ref") or "")
        selector = str(args.get("selector") or "")
        text = str(args.get("text") or "")
        x = args.get("x")
        y = args.get("y")
        has_xy = isinstance(x, (int, float)) and isinstance(y, (int, float))
        if not ref and not selector and not text and not has_xy:
            reply({"ok": False, "error": 'browser_click needs "ref", "selector", "text", or ("x", "y").'})
            return
        phantom = _phantom_enabled()
        script = browser_scripts.click_script(
            ref=ref,
            selector=selector,
            text=text,
            x=float(x) if has_xy else None,
            y=float(y) if has_xy else None,
            button=str(args.get("button") or "left"),
            double_click=bool(args.get("double_click")),
            phantom=phantom,
        )
        settle = _PHANTOM_SETTLE_MS if phantom else _INTERACTION_SETTLE_MS
        self._run_page_script(args, reply, "use", script, "helios", after_ms=settle, watch_nav=True)

    def _tool_hover(self, args: dict, reply: Reply) -> None:
        ref = str(args.get("ref") or "")
        selector = str(args.get("selector") or "")
        text = str(args.get("text") or "")
        x = args.get("x")
        y = args.get("y")
        has_xy = isinstance(x, (int, float)) and isinstance(y, (int, float))
        if not ref and not selector and not text and not has_xy:
            reply({"ok": False, "error": 'browser_hover needs "ref", "selector", "text", or ("x", "y").'})
            return
        phantom = _phantom_enabled()
        script = browser_scripts.hover_script(
            ref=ref, selector=selector, text=text,
            x=float(x) if has_xy else None,
            y=float(y) if has_xy else None,
            phantom=phantom,
        )
        self._run_page_script(args, reply, "use", script, "helios", after_ms=90 if phantom else 30)

    def _tool_type(self, args: dict, reply: Reply) -> None:
        if not isinstance(args.get("text"), str):
            reply({"ok": False, "error": 'browser_type needs "text".'})
            return
        phantom = _phantom_enabled()
        submit = bool(args.get("submit"))
        script = browser_scripts.type_script(
            ref=str(args.get("ref") or ""),
            selector=str(args.get("selector") or ""),
            text=args["text"],
            clear=args.get("clear", True) is not False,
            submit=submit,
            phantom=phantom,
        )
        settle = (_PHANTOM_SETTLE_MS if phantom else _INTERACTION_SETTLE_MS) if submit else (60 if phantom else 0)
        self._run_page_script(args, reply, "use", script, "helios", after_ms=settle, watch_nav=submit)

    def _tool_select(self, args: dict, reply: Reply) -> None:
        ref = str(args.get("ref") or "")
        selector = str(args.get("selector") or "")
        if not ref and not selector:
            reply({"ok": False, "error": 'browser_select needs "ref" or "selector".'})
            return
        val = args.get("value")
        lbl = args.get("label")
        if val is None and lbl is None:
            reply({"ok": False, "error": 'browser_select needs "value" or "label".'})
            return
        script = browser_scripts.select_script(
            ref=ref, selector=selector,
            value=str(val) if val is not None else None,
            label=str(lbl) if lbl is not None else None,
            phantom=_phantom_enabled(),
        )
        self._run_page_script(args, reply, "use", script, "helios", after_ms=60)

    def _tool_scroll(self, args: dict, reply: Reply) -> None:
        script = browser_scripts.scroll_script(
            ref=str(args.get("ref") or ""),
            selector=str(args.get("selector") or ""),
            direction=str(args.get("direction") or ("down" if not args.get("ref") and not args.get("selector") and not args.get("to") else "")),
            amount=int(args.get("amount") or 500),
            to=str(args.get("to") or ""),
            phantom=_phantom_enabled(),
        )
        self._run_page_script(args, reply, "use", script, "helios", after_ms=50)

    def _tool_press_key(self, args: dict, reply: Reply) -> None:
        key = str(args.get("key") or "").strip()
        if not key:
            reply({"ok": False, "error": 'browser_press_key needs "key".'})
            return
        mods = args.get("modifiers") if isinstance(args.get("modifiers"), list) else None
        script = browser_scripts.press_key_script(
            key=key,
            ref=str(args.get("ref") or ""),
            selector=str(args.get("selector") or ""),
            modifiers=mods,
        )
        self._run_page_script(args, reply, "use", script, "helios", after_ms=60, watch_nav=(key.lower() == "enter"))

    def _tool_wait_for(self, args: dict, reply: Reply) -> None:
        view = self._view_for(args, reply)
        if view is None:
            return
        cwd = self._call_cwd(args)
        selector = str(args.get("selector") or "")
        text = str(args.get("text") or "")
        text_gone = str(args.get("text_gone") or "")
        url_contains = str(args.get("url_contains") or "")
        if not (selector or text or text_gone or url_contains):
            reply({"ok": False, "error": 'browser_wait_for needs "selector", "text", "text_gone", or "url_contains".'})
            return
        timeout_ms = args.get("timeout_ms")
        timeout_ms = max(100, min(20_000, int(timeout_ms))) if isinstance(timeout_ms, int) else 10_000
        script = browser_scripts.wait_check_script(
            selector=selector, text=text, text_gone=text_gone, url_contains="",
        )

        def start() -> None:
            deadline = time.monotonic() + (timeout_ms / 1000.0)

            def probe() -> bool:
                if not self._alive(view, reply):
                    return False
                if not self._shareable(view, view.get_uri() or "", cwd, reply):
                    return False

                def on_res(source, result) -> None:
                    try:
                        data = json.loads(source.evaluate_javascript_finish(result).to_string())
                    except Exception:
                        data = {"matched": False}
                    url = str(data.get("url") or "")
                    matches_url = not url_contains or url_contains in url or url_contains in browser_target.delocalize(url)
                    if data.get("matched") and matches_url:
                        if not self._shareable(view, url, cwd, reply):
                            return
                        reply({**self._describe(view, cwd), "matched": True})
                        return
                    if time.monotonic() >= deadline:
                        reply({"ok": False, "error": "Timed out waiting for condition on page."})
                        return
                    GLib.timeout_add(75, probe)

                view.evaluate_javascript(script, -1, "helios", None, None, on_res)
                return False

            probe()

        self._consent_for_view(view, args, "read", start, reply)

    def _tool_eval(self, args: dict, reply: Reply) -> None:
        expr = str(args.get("expression") or "").strip()
        if not expr:
            reply({"ok": False, "error": 'browser_eval needs "expression".'})
            return
        script = browser_scripts.eval_script(expr)
        self._run_page_script(args, reply, "use", script, None)

    def _tool_console(self, args: dict, reply: Reply) -> None:
        clear = bool(args.get("clear"))
        inc_net = bool(args.get("include_network"))
        if clear:
            net_part = ", network: (window.__heliosNetwork || []).splice(0)" if inc_net else ""
            script = f"JSON.stringify({{ok: true, messages: (window.__heliosConsole || []).splice(0){net_part}}})"
        else:
            net_part = ", network: (window.__heliosNetwork || []).slice()" if inc_net else ""
            script = f"JSON.stringify({{ok: true, messages: (window.__heliosConsole || []).slice(){net_part}}})"
        # The page's own world: the capture script lives there.
        self._run_page_script(args, reply, "read", script, None)

    def _tool_network(self, args: dict, reply: Reply) -> None:
        script = (
            "JSON.stringify({ok: true, requests: (window.__heliosNetwork || []).splice(0)})"
            if args.get("clear")
            else "JSON.stringify({ok: true, requests: (window.__heliosNetwork || []).slice()})"
        )
        self._run_page_script(args, reply, "read", script, None)

    def _tool_tabs(self, args: dict, reply: Reply) -> None:
        cwd = self._call_cwd(args)
        selected = self._selected_view()
        reply({"ok": True, "tabs": [
            {**self._describe(view, cwd), "selected": view is selected}
            for view in self._views.values()
        ]})

    def _tool_select_tab(self, args: dict, reply: Reply) -> None:
        view = self._view_for(args, reply)
        if view is None:
            return
        page = self._tab_view.get_page(view)
        if page is not None:
            self._tab_view.set_selected_page(page)
            self._on_reveal()
        reply(self._describe(view, self._call_cwd(args)))

    def _tool_close_tab(self, args: dict, reply: Reply) -> None:
        view = self._view_for(args, reply)
        if view is None:
            return
        tab_id = view._helios_tab_id
        self._tab_view.close_page(self._tab_view.get_page(view))
        reply({"ok": True, "closed": tab_id, "remaining_tabs": len(self._views)})

    # ── consent ─────────────────────────────────────────────────────────
    #
    # Same rule as the Claude desktop browser: the project's files and
    # loopback servers are the agent's own work; any other site (which may hold
    # the person's sign-ins) or file asks first. A yes covers that tab while it
    # stays on the same site; "Always" is per host and persisted.

    def _call_cwd(self, args: dict) -> str:
        # An agent call carries its session's folder (possibly none); only the
        # person's own address bar uses the selected chat's.
        return str(args["_cwd"]) if "_cwd" in args else str(self._cwd() or "")

    def _shareable(self, view, url: str, cwd: str, reply: Reply | None = None) -> bool:
        scope = consent_scope(url, cwd)
        ok = not scope or scope == getattr(view, "_helios_grant", None) or scope in _always_allowed()
        if not ok and reply is not None:
            reply({"ok": False, "error": "The page changed; ask again to use it."})
        return ok

    def _consent_for_view(self, view, args: dict, verb: str, proceed: Callable[[], None], reply: Reply) -> None:
        nav = view._helios_navigation
        if not nav.committed:
            reply({"ok": False, "error": "This tab has no loaded page. Open a page or retry the preview."})
            return
        cwd = self._call_cwd(args)
        if self._shareable(view, view.get_uri() or "", cwd):
            proceed()
            return
        scope = consent_scope(view.get_uri() or "", cwd)

        def granted() -> None:
            # Consent was for what the person was shown, not wherever the tab
            # went while they decided.
            if not self._alive(view, reply):
                return
            if consent_scope(view.get_uri() or "", cwd) != scope:
                reply({"ok": False, "error": "The page changed while waiting for consent; try again."})
                return
            view._helios_grant = scope
            proceed()

        self._consent(scope, args, verb, granted, reply)

    def _consent(self, scope: str, args: dict, verb: str, proceed: Callable[[], None], reply: Reply) -> None:
        if not scope or scope in _always_allowed():
            proceed()
            return
        if not self._is_current():
            reply({"ok": False, "error": "Switch to the chat that requested browser access to approve it."})
            return
        agent = " ".join(str(args.get("_agent") or "The agent").split())[:40]
        if is_web_scope(scope):
            heading = f"Let {agent} {verb} {scope}?"
            body = ("It can load this site and see its text and screenshots, including "
                    "anything you are signed in to in the Helios browser.")
        elif os.path.isabs(scope):
            heading = f"Let {agent} {verb} {'files in another folder' if os.path.isdir(scope) else 'a file outside its folder'}?"
            body = scope
        else:
            heading = f"Let {agent} {verb} this page?"
            body = scope[:300]
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("deny", "Deny")
        dialog.add_response("once", "Allow")
        if is_web_scope(scope):
            dialog.add_response("always", f"Always allow {scope}")
            dialog.set_response_appearance("always", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("deny")
        dialog.set_close_response("deny")

        expired: list[bool] = []

        def answered(_dialog, response: str) -> None:
            if expired:
                return  # the agent was already told; a late yes must do nothing
            GLib.source_remove(timer)
            if response == "deny":
                reply({"ok": False, "error": f"The person declined access to {scope}."})
                return
            if not self._is_current():
                reply({"ok": False, "error": "The browser request belongs to another chat."})
                return
            if response == "always":
                # Re-read: another dialog may have added a host meanwhile.
                ui_state.store().set(ALLOWED_HOSTS_KEY, sorted(_always_allowed() | {scope}))
            _guarded(reply, proceed)

        def expire() -> bool:
            expired.append(True)
            dialog.force_close()
            reply({"ok": False, "error": "The person did not answer in time; ask again."})
            return False

        timer = GLib.timeout_add(_CONSENT_DEADLINE_MS, expire)
        dialog.connect("response", answered)
        self._on_reveal()
        dialog.present(self)

    # ── tabs and loading ────────────────────────────────────────────────

    def _new_view(self, related=None):
        WebKit = self._webkit
        view = WebKit.WebView(related_view=related) if related else WebKit.WebView(
            web_context=self._context, network_session=self._session)
        view.set_hexpand(True)
        view.set_vexpand(True)
        settings = view.get_settings()
        settings.set_enable_developer_extras(True)
        # Agent-written reports often omit <meta charset>; WebKit would read
        # them as Latin-1 and turn every "→" into mojibake.
        settings.set_default_charset("utf-8")
        WebKit_ = self._webkit
        view.get_user_content_manager().add_script(WebKit_.UserScript.new(
            _CONSOLE_CAPTURE, WebKit_.UserContentInjectedFrames.TOP_FRAME,
            WebKit_.UserScriptInjectionTime.START, None, None))
        view._helios_dialogs = []
        view._helios_navigation = _Navigation("", status="new tab")
        view.connect("load-changed", self._on_load_changed)
        view.connect("load-failed", self._on_load_failed)
        view.connect("decide-policy", self._on_decide_policy)
        view.connect("create", self._on_create)
        view.connect("script-dialog", self._on_script_dialog)
        view.connect("web-process-terminated", self._on_web_process_terminated)
        for prop in ("title", "uri", "is-loading", "estimated-load-progress"):
            view.connect(f"notify::{prop}", self._on_view_changed)
        return view

    def _on_script_dialog(self, view, dialog) -> bool:
        """Capture alert/confirm/prompt messages instead of stalling JS eval."""
        try:
            msg = str(dialog.get_message() or "")
            kind = str(dialog.get_dialog_type().value_nick)
            dialogs = getattr(view, "_helios_dialogs", None)
            if isinstance(dialogs, list):
                dialogs.append({"type": kind, "message": msg[:500]})
                if len(dialogs) > 20:
                    del dialogs[:-20]
            if kind == "confirm":
                dialog.confirm_set_confirmed(True)
            elif kind == "prompt":
                dialog.prompt_set_text(dialog.prompt_get_default_text() or "")
        except Exception:
            pass
        return True

    def _on_web_process_terminated(self, view, reason) -> None:
        if self._is_open(view):
            _log.warning("Preview renderer stopped (%s)", reason.value_nick)
            nav = view._helios_navigation
            nav.committed = False
            self._settle(view, nav, "failed", "The page renderer stopped.")

    def _add_tab(self, view):
        view._helios_tab_id = uuid4().hex
        self._views[view._helios_tab_id] = view
        page = self._tab_view.append(view)
        page.set_title("New tab")
        self._stack.set_visible_child_name("tabs")
        return view

    def _load(self, view, target: str, start: Callable[[], None] | None = None,
              on_loaded: Callable[[_Navigation], None] | None = None) -> None:
        old = view._helios_navigation
        before = view.get_uri() or ""
        nav = _Navigation(target, started=start is None, same_document=(
            start is not None and old.committed and before != target
            and before.split("#", 1)[0] == target.split("#", 1)[0]
        ))
        view._helios_navigation = nav
        if old.pending:
            self._settle(view, old, "superseded", "Another navigation replaced this request.")
        if on_loaded is not None:
            nav.waiters.append(on_loaded)

        def expired() -> bool:
            nav.timer = 0
            self._settle(view, nav, "still loading", "This page is taking too long to load.")
            return False

        nav.timer = GLib.timeout_add(_LOAD_TIMEOUT_MS, expired)
        self._update_tab(view)
        if start is not None:
            start()

    def _settle(self, view, nav: _Navigation, status: str, error: str = "") -> None:
        if nav.timer:
            GLib.source_remove(nav.timer)
            nav.timer = 0
        nav.status, nav.error = status, error
        waiters, nav.waiters = nav.waiters, []
        if self._is_open(view) and view._helios_navigation is nav:
            self._update_tab(view)
        for waiter in waiters:
            try:
                waiter(nav)
            except Exception:
                _log.exception("browser load waiter failed")

    def _on_load_changed(self, view, event) -> None:
        if not self._is_open(view):
            return
        nav = view._helios_navigation
        load_event = self._webkit.LoadEvent
        if event == load_event.STARTED:
            if nav.pending and not nav.committed:
                nav.started = True
            else:
                self._load(view, view.get_uri() or "")
        elif nav.pending and nav.started:
            if event == load_event.COMMITTED:
                nav.committed = True
                nav.target = view.get_uri() or nav.target
            elif event == load_event.FINISHED and nav.committed:
                # Notifications for the title can arrive just after FINISHED.
                # Keep the finished request's identity across the callback.
                def finished() -> bool:
                    if self._is_open(view) and view._helios_navigation is nav and nav.pending:
                        error = nav.response_error
                        self._settle(view, nav, "failed" if error else "loaded", error)
                    return False

                GLib.timeout_add(0 if view.get_title() else 200, finished)

    def _on_load_failed(self, view, _event, _uri, error) -> bool:
        # Cancellation and its FINISHED can straddle STARTED for another
        # request. Neither tells us that the current request failed.
        cancelled = error.matches(
            self._webkit.network_error_quark(), int(self._webkit.NetworkError.CANCELLED),
        )
        if not cancelled and self._is_open(view):
            nav = view._helios_navigation
            if nav.pending and nav.started:
                self._settle(view, nav, "failed", error.message)
        return True  # the native retry banner owns the failure state

    def _on_decide_policy(self, view, decision, kind) -> bool:
        if (kind != self._webkit.PolicyDecisionType.RESPONSE
                or not self._is_open(view) or not decision.is_main_frame_main_resource()):
            return False
        nav = view._helios_navigation
        if not nav.pending or not nav.started:
            return False
        code = decision.get_response().get_status_code()
        if not decision.is_mime_type_supported():
            message = "The browser cannot display this file type."
            if code >= 400:
                message = f"The server returned HTTP {code} with a file type the browser cannot display."
            self._settle(view, nav, "failed", message)
            decision.ignore()
            return True
        if code >= 400:
            nav.response_error = f"The server returned HTTP {code}."
        return False

    def _on_create(self, view, _action):
        """Links that target a new window open as a tab beside their opener."""
        child = self._add_tab(self._new_view(related=view))
        if getattr(view, "_helios_grant", None):
            child._helios_grant = view._helios_grant
        self._tab_view.set_selected_page(self._tab_view.get_page(child))
        return child

    def _on_view_changed(self, view, pspec) -> None:
        if not self._is_open(view):
            return
        grant = getattr(view, "_helios_grant", None)
        if pspec.name == "uri" and grant and consent_scope(view.get_uri() or "", self._cwd()) != grant:
            # Left the allowed site: coming back later must ask again.
            view._helios_grant = None
        nav = view._helios_navigation
        if (pspec.name in {"uri", "is-loading"} and nav.pending and nav.same_document
                and not nav.started and not view.is_loading() and view.get_uri() == nav.target):
            # Moving between fragments can update the URI without a page load.
            nav.committed = True
            self._settle(view, nav, "loaded")
        else:
            self._update_tab(view)

    def _on_page_detached(self, _tab_view, page, _position) -> None:
        view = page.get_child()
        self._views.pop(view._helios_tab_id, None)
        self._settle(view, view._helios_navigation, "closed", "The tab was closed.")
        # Related tabs can share a WebKit process. Closing a tab must not
        # forcibly terminate the renderer used by its opener or siblings.
        view.stop_loading()
        if not self._views:
            self._stack.set_visible_child_name("empty")
        self._sync_toolbar()

    def _update_tab(self, view) -> None:
        nav = view._helios_navigation
        page = self._tab_view.get_page(view)
        title = view.get_title() if nav.committed else ""
        page.set_title(title or browser_target.delocalize(self._tab_uri(view)) or "New tab")
        page.set_loading(nav.status == "loading")
        if view is self._selected_view():
            self._sync_toolbar()

    def _tab_uri(self, view) -> str:
        nav = view._helios_navigation
        current = view.get_uri() if nav.committed else ""
        return current or nav.target

    # ── toolbar ─────────────────────────────────────────────────────────

    def _button(self, bar: Gtk.Box, icon: str, tooltip: str, callback) -> Gtk.Button:
        button = Gtk.Button.new_from_icon_name(icon)
        button.add_css_class("flat")
        button.set_tooltip_text(tooltip)
        button.connect("clicked", lambda *_: callback())
        bar.append(button)
        return button

    def _selected_view(self):
        page = self._tab_view.get_selected_page()
        return page.get_child() if page is not None else None

    def _sync_toolbar(self) -> None:
        view = self._selected_view()
        nav = view._helios_navigation if view is not None else None
        url = self._tab_uri(view) if view is not None else ""
        self._back.set_sensitive(bool(view and view.can_go_back()))
        self._forward.set_sensitive(bool(view and view.can_go_forward()))
        self._reload.set_sensitive(bool(url))
        self._external.set_sensitive(bool(url and browser_target.external_uri(url)))
        self._address.set_progress_fraction(view.get_estimated_load_progress()
                                            if nav and nav.status == "loading" else 0)
        error = nav.error if nav and nav.status in {"failed", "still loading"} else ""
        self._banner.set_button_label("Retry" if url else "")
        self._banner.set_title(error[:240])
        self._banner.set_revealed(bool(error))
        if not self._address.has_focus():
            self._address.set_text(browser_target.delocalize(url))

    def _reload_page(self, view, url: str) -> Callable[[], None]:
        if view._helios_navigation.committed and view.get_uri() == url:
            return view.reload
        return lambda: view.load_uri(url)

    def _go(self, action: str) -> None:
        view = self._selected_view()
        if view is None:
            return
        if action == "reload" and (url := self._tab_uri(view)):
            self._load(view, url, self._reload_page(view, url))
        elif action == "back" and view.can_go_back():
            self._load(view, view.get_back_forward_list().get_back_item().get_uri(), view.go_back)
        elif action == "forward" and view.can_go_forward():
            self._load(view, view.get_back_forward_list().get_forward_item().get_uri(), view.go_forward)

    def _on_address_activate(self, entry: Gtk.Entry) -> None:
        try:
            url = preview_url(entry.get_text(), self._cwd())
        except TargetError as exc:
            entry.add_css_class("error")
            entry.set_tooltip_text(str(exc))
            self._show_browser_error(str(exc))
            return
        entry.remove_css_class("error")
        entry.set_tooltip_text(None)
        self.open(url, new_tab=self._selected_view() is None)
        self._selected_view().grab_focus()

    def _new_blank_tab(self) -> None:
        view = self._add_tab(self._new_view())
        self._tab_view.set_selected_page(self._tab_view.get_page(view))
        self._address.set_text("")
        self._address.grab_focus()

    def _open_external(self) -> None:
        view = self._selected_view()
        if view is not None:
            def failed(message):
                if view is self._selected_view():
                    self._show_browser_error(message)

            launch_external(self.get_root(), self._tab_uri(view), failed)

    def _show_browser_error(self, message: str) -> None:
        self._banner.set_button_label("")
        self._banner.set_title(message[:240])
        self._banner.set_revealed(True)

    # ── helpers ─────────────────────────────────────────────────────────

    def _view_for(self, args: dict, reply: Reply):
        tab = args.get("tab")
        view = self._views.get(str(tab)) if tab else self._selected_view()
        if view is None:
            reply({"ok": False, "error": "No such tab; call browser_open first." if tab is None
                   else f"No tab {tab}; call browser_tabs for the open ones."})
        return view

    def _alive(self, view, reply: Reply) -> bool:
        if self._is_open(view):
            return True
        reply({"ok": False, "error": "The tab was closed."})
        return False

    def _is_open(self, view) -> bool:
        return view is not None and self._views.get(getattr(view, "_helios_tab_id", "")) is view

    def _describe(self, view, cwd: str, nav: _Navigation | None = None) -> dict:
        if not self._is_open(view):
            return {"ok": False, "error": "The tab was closed."}
        current = view._helios_navigation
        nav = nav or current
        url = self._tab_uri(view) if nav is current else nav.target
        title = (view.get_title() or "") if nav is current and nav.committed else ""
        error = nav.error
        if url and not self._shareable(view, url, cwd):
            # A page the person reached themselves: say where, not what. A
            # helios-file host is a project key, which is itself a secret.
            parts = urlsplit(url)
            url = f"{parts.scheme}://{parts.hostname}/" \
                if parts.hostname and parts.scheme in ("http", "https") else "(not shared)"
            title = "(not shared)"
            if error:
                error = "The preview did not load."
        else:
            url = browser_target.delocalize(url)
        result = {"ok": not error, "tab": view._helios_tab_id,
                  "title": title, "url": url, "status": nav.status}
        if error:
            result["error"] = error
        return result
