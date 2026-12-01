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
from urllib.parse import unquote, urlsplit
from typing import Callable
from uuid import uuid4

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk  # noqa: E402

from helios import paths  # noqa: E402
from helios.backend import ui_state  # noqa: E402
from helios.backend import browser_target  # noqa: E402
from helios.backend.browser_target import (  # noqa: E402
    TargetError,
    consent_scope,
    is_web_scope,
    localize,
    resolve,
)
from helios.backend.media import media_path  # noqa: E402
from helios.backend.transcript import ImageRef  # noqa: E402
from helios.log import get_logger  # noqa: E402

_log = get_logger("browser")

ALLOWED_HOSTS_KEY = "browser_allowed_hosts"
_LOAD_TIMEOUT_MS = 20_000
# Below the MCP server's own timeout, so a wedged page still gets an answer.
_CALL_DEADLINE_MS = 30_000
# OpenRouter's in-process MCP client caps a message at 1 MiB of JSON.
_MAX_PNG_BYTES = 600_000
# Long enough to decide, short enough to answer before the MCP call times out.
_CONSENT_DEADLINE_MS = 170_000
_MAX_FILE_BYTES = 64 * 1024 * 1024
_DEFAULT_READ_CHARS = 20_000
# An isolated script world: the page's own JS cannot shadow what we call.
_READ_SCRIPT = (
    "JSON.stringify({title: document.title, url: location.href,"
    " text: document.body ? document.body.innerText : ''})"
)

# Installed at document start in the page's own world so it sees the page's
# console. Its buffer is page-controlled data, like any page text.
_CONSOLE_CAPTURE = r"""(() => {
  if (window.__heliosConsole) return;
  const log = window.__heliosConsole = [];
  const push = (level, args) => {
    try {
      const text = Array.from(args).map(a => {
        if (typeof a === "string") return a;
        try { return JSON.stringify(a); } catch (e) { return String(a); }
      }).join(" ").slice(0, 2000);
      log.push({level, text, time: Date.now()});
      if (log.length > 200) log.shift();
    } catch (e) {}
  };
  for (const level of ["log", "info", "warn", "error", "debug"]) {
    const original = console[level];
    console[level] = function (...args) { push(level, args); return original.apply(this, args); };
  }
  addEventListener("error", e => push("error", [`${e.message} (${e.filename || ""}:${e.lineno || 0})`]));
  addEventListener("unhandledrejection", e => push("error", ["Unhandled rejection: " + ((e.reason && e.reason.message) || e.reason)]));
})();"""

_CLICK_SCRIPT = r"""(() => {
  const selector = %s, wanted = %s;
  let el = null;
  if (selector) {
    try { el = document.querySelector(selector); }
    catch (e) { return JSON.stringify({ok: false, error: "Bad selector: " + e.message}); }
  } else if (wanted) {
    const needle = wanted.toLowerCase();
    el = Array.from(document.querySelectorAll(
      "a,button,input[type=submit],input[type=button],[role=button],summary,label"
    )).find(e => ((e.innerText || e.value || "").toLowerCase().includes(needle)));
  }
  if (!el) return JSON.stringify({ok: false, error: "No element matched."});
  el.scrollIntoView({block: "center"});
  el.click();
  return JSON.stringify({ok: true, element: el.tagName.toLowerCase() + (el.id ? "#" + el.id : ""),
                         text: (el.innerText || el.value || "").slice(0, 80)});
})()"""

# React and friends track the value property on the element; the prototype's
# native setter plus input/change events is what makes them see the change.
_TYPE_SCRIPT = r"""(() => {
  const selector = %s, value = %s, submit = %s;
  let el;
  try { el = selector ? document.querySelector(selector) : document.activeElement; }
  catch (e) { return JSON.stringify({ok: false, error: "Bad selector: " + e.message}); }
  if (!el || el === document.body) return JSON.stringify({ok: false, error: "No element matched."});
  el.focus();
  if (el.isContentEditable) {
    el.textContent = value;
  } else {
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
    if (descriptor && descriptor.set) descriptor.set.call(el, value); else el.value = value;
  }
  el.dispatchEvent(new Event("input", {bubbles: true}));
  el.dispatchEvent(new Event("change", {bubbles: true}));
  if (submit) {
    if (el.form && el.form.requestSubmit) el.form.requestSubmit();
    else for (const type of ["keydown", "keypress", "keyup"])
      el.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter", keyCode: 13, bubbles: true}));
  }
  return JSON.stringify({ok: true, element: el.tagName.toLowerCase() + (el.id ? "#" + el.id : "")});
})()"""

Reply = Callable[[dict], None]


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


def _deadline(reply: Reply) -> None:
    def expire() -> bool:
        reply({"ok": False, "error": "The page did not answer in time."})
        return False

    GLib.timeout_add(_CALL_DEADLINE_MS, expire)


def _serve_project_file(request) -> None:
    """``helios-file://<root>/<path>``: only files still inside that root.

    The check runs on the file actually opened (its /proc/self/fd link), so a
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
        fd = os.open(os.path.join(root, unquote(request.get_path()).lstrip("/")),
                     os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
        real = os.readlink(f"/proc/self/fd/{fd}")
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
    guess = mimetypes.guess_type(path)[0] or ""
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


def _load_webkit():
    try:
        gi.require_version("WebKit", "6.0")
        from gi.repository import WebKit
    except (ImportError, ValueError):
        return None
    return WebKit


class _BrowserEngine:
    def __init__(self) -> None:
        self.webkit = _load_webkit()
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
        self._engine = _BrowserEngine()
        self.available = self._engine.webkit is not None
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

    def handle_call(self, scope: object, tool: str, args: dict, reply: Reply) -> None:
        self._pane_for(scope, args["_cwd"]).handle_call(tool, args, reply)

    def _pane_for(self, scope: object, cwd: str) -> BrowserPane:
        if cwd:
            self._scope_cwds[scope] = cwd
        pane = self._panes.get(scope)
        if pane is None:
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
        self._waiters: dict[object, list[Callable[[str], None]]] = {}
        engine = engine or _BrowserEngine()
        self._webkit = engine.webkit
        self.available = self._webkit is not None
        if not self.available:
            page = Adw.StatusPage(
                icon_name="web-browser-symbolic",
                title="Browser unavailable",
                description="Install gir1.2-webkit-6.0 and restart Helios.",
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
        self._address.update_property([Gtk.AccessibleProperty.LABEL], ["Address"])
        self._address.connect("activate", self._on_address_activate)
        bar.append(self._address)
        self._button(bar, "tab-new-symbolic", "New tab", self._new_blank_tab)
        self._button(bar, "camera-photo-symbolic", "Add a screenshot of this page to the chat", self._attach_snapshot)
        self._external = self._button(bar, "external-link-symbolic", "Open in your browser", self._open_external)
        self._button(bar, "window-close-symbolic", "Hide browser (Ctrl+Shift+B)", on_close)
        self.append(bar)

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
        self.append(self._stack)
        self._sync_toolbar()

    # ── public ──────────────────────────────────────────────────────────

    @property
    def has_pending_waiters(self) -> bool:
        return any(bool(waiters) for waiters in self._waiters.values())

    def close_all_tabs(self) -> None:
        """Close all tabs and terminate their WebKit web processes."""
        if not self.available:
            return
        views = list(self._views.values())
        self._views.clear()
        for view in views:
            self._settle(view, "closed")
            terminate = getattr(view, "terminate_web_process", None)
            if callable(terminate):
                try:
                    terminate()
                except Exception:
                    pass
            page = self._tab_view.get_page(view)
            if page is not None:
                try:
                    self._tab_view.close_page(page)
                except Exception:
                    pass
        self._waiters.clear()
        self._stack.set_visible_child_name("empty")
        self._sync_toolbar()

    def open(self, url: str, *, new_tab: bool = True, on_loaded: Callable | None = None):
        """Load ``url`` and select its tab; ``on_loaded(view, status)`` once it settles."""
        view = self._selected_view()
        if new_tab or view is None:
            view = self._add_tab(self._new_view())
        settled = (lambda status: on_loaded(view, status)) if on_loaded else None
        self._load(view, lambda: view.load_uri(url), settled)
        self._tab_view.set_selected_page(self._tab_view.get_page(view))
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
        reply = _once(reply)
        if not self.available:
            reply({"ok": False, "error": "The Helios browser pane needs gir1.2-webkit-6.0."})
            return
        handler = getattr(self, f"_tool_{tool.removeprefix('browser_')}", None)
        if handler is None:
            reply({"ok": False, "error": f"Unknown browser tool: {tool}"})
            return
        _guarded(reply, handler, args, reply)

    # ── agent tools ─────────────────────────────────────────────────────

    def _tool_open(self, args: dict, reply: Reply) -> None:
        if not args.get("url"):
            # Claude defers MCP schemas, so a first call may guess the name.
            reply({"ok": False, "error": 'browser_open needs "url": a file path, localhost:PORT or URL.'})
            return
        cwd = self._call_cwd(args)
        try:
            url = localize(resolve(str(args["url"]), cwd), cwd)
        except TargetError as exc:
            reply({"ok": False, "error": str(exc)})
            return

        def go() -> None:
            self._on_reveal()
            view = self.open(url, new_tab=args.get("new_tab", True) is not False,
                             on_loaded=lambda view, status: reply(self._describe(view, status, cwd)))
            view._helios_grant = consent_scope(url, cwd)

        self._consent(consent_scope(url, cwd), args, "open", go, reply)

    def _tool_navigate(self, args: dict, reply: Reply) -> None:
        view = self._view_for(args, reply)
        if view is None:
            return
        cwd = self._call_cwd(args)
        action, target = args.get("action"), args.get("url")
        done = lambda status: reply(self._describe(view, status, cwd))  # noqa: E731
        history = view.get_back_forward_list()
        if target:
            try:
                url = localize(resolve(str(target), cwd), cwd)
            except TargetError as exc:
                reply({"ok": False, "error": str(exc)})
                return
            start = lambda: view.load_uri(url)  # noqa: E731
        elif action == "back" and view.can_go_back():
            url, start = history.get_back_item().get_uri(), view.go_back
        elif action == "forward" and view.can_go_forward():
            url, start = history.get_forward_item().get_uri(), view.go_forward
        elif action == "reload":
            # Re-checked: a reload re-reads a file whose symlink may have moved.
            url, start = view.get_uri() or "", view.reload
        else:
            reply({"ok": False, "error": "Give a url, or an action this tab can take (back, forward, reload)."})
            return
        scope = consent_scope(url, cwd)

        def go() -> None:
            if self._alive(view, reply):
                view._helios_grant = scope
                self._load(view, start, done)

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

        def finished(source, result) -> None:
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
                   "url": page.get("url") or "", "text": text[:limit], "truncated": len(text) > limit})

        def run() -> None:
            if self._alive(view, reply):
                _deadline(reply)
                view.evaluate_javascript(_READ_SCRIPT, -1, "helios", None, None, finished)

        self._consent_for_view(view, args, "read", run, reply)

    def _tool_screenshot(self, args: dict, reply: Reply) -> None:
        view = self._view_for(args, reply)
        if view is None:
            return
        cwd = self._call_cwd(args)
        WebKit = self._webkit
        shown: list[str] = []

        def finished(source, result) -> None:
            try:
                png = _bounded_png(source.get_snapshot_finish(result).save_to_png_bytes().get_data())
            except Exception as exc:
                reply({"ok": False, "error": f"Could not capture the page: {exc}"})
                return
            if (view.get_uri() or "") != shown[0]:
                reply({"ok": False, "error": "The page changed during the screenshot; try again."})
                return
            reply({**self._describe(view, "loaded", cwd), "png_base64": base64.b64encode(png).decode()})

        def snap() -> bool:
            if not self._is_current():
                reply({"ok": False, "error": "Switch to the chat that owns this tab to capture it."})
                return False
            if self._alive(view, reply) and self._shareable(view, view.get_uri() or "", cwd, reply):
                shown.append(view.get_uri() or "")
                view.get_snapshot(WebKit.SnapshotRegion.VISIBLE, WebKit.SnapshotOptions.NONE, None, finished)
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
            _deadline(reply)
            GLib.timeout_add(150, lambda: _guarded(reply, snap) or False)

        self._consent_for_view(view, args, "see", capture, reply)

    def _run_page_script(self, args: dict, reply: Reply, verb: str, script: str,
                         world: str | None, after_ms: int = 0) -> None:
        """Run ``script`` (which returns JSON) in a tab after consent; reply
        with its result merged into the page description."""
        view = self._view_for(args, reply)
        if view is None:
            return
        cwd = self._call_cwd(args)

        def finished(source, result) -> None:
            try:
                outcome = json.loads(source.evaluate_javascript_finish(result).to_string())
            except Exception as exc:
                reply({"ok": False, "error": f"The page did not answer: {exc}"})
                return
            if not isinstance(outcome, dict) or outcome.get("ok") is False:
                reply(outcome if isinstance(outcome, dict) else {"ok": False, "error": "Unexpected page result."})
                return

            def answer() -> bool:
                if self._alive(view, reply):
                    reply({**self._describe(view, "loading" if view.is_loading() else "loaded", cwd), **outcome})
                return False

            GLib.timeout_add(after_ms, answer) if after_ms else answer()

        def run() -> None:
            if self._alive(view, reply):
                _deadline(reply)
                view.evaluate_javascript(script, -1, world, None, None, finished)

        self._consent_for_view(view, args, verb, run, reply)

    def _tool_click(self, args: dict, reply: Reply) -> None:
        selector, text = str(args.get("selector") or ""), str(args.get("text") or "")
        if not selector and not text:
            reply({"ok": False, "error": 'browser_click needs "selector" or "text".'})
            return
        script = _CLICK_SCRIPT % (json.dumps(selector), json.dumps(text))
        self._run_page_script(args, reply, "use", script, "helios", after_ms=500)

    def _tool_type(self, args: dict, reply: Reply) -> None:
        if not isinstance(args.get("text"), str):
            reply({"ok": False, "error": 'browser_type needs "text".'})
            return
        script = _TYPE_SCRIPT % (json.dumps(str(args.get("selector") or "")), json.dumps(args["text"]),
                                 json.dumps(bool(args.get("submit"))))
        self._run_page_script(args, reply, "use", script, "helios", after_ms=500 if args.get("submit") else 0)

    def _tool_console(self, args: dict, reply: Reply) -> None:
        script = ("JSON.stringify({ok: true, messages: (window.__heliosConsole || []).slice()})"
                  if not args.get("clear") else
                  "JSON.stringify({ok: true, messages: (window.__heliosConsole || []).splice(0)})")
        # The page's own world: the capture script lives there.
        self._run_page_script(args, reply, "read", script, None)

    def _tool_tabs(self, args: dict, reply: Reply) -> None:
        cwd = self._call_cwd(args)
        selected = self._selected_view()
        reply({"ok": True, "tabs": [
            {**self._describe(view, "loading" if view.is_loading() else "loaded", cwd),
             "selected": view is selected}
            for view in self._views.values()
        ]})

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
        elif scope.startswith("/"):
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
        view.connect("load-changed", self._on_load_changed)
        view.connect("load-failed", self._on_load_failed)
        view.connect("create", self._on_create)
        for prop in ("title", "uri", "is-loading"):
            view.connect(f"notify::{prop}", self._on_view_changed)
        return view

    def _add_tab(self, view):
        view._helios_tab_id = uuid4().hex
        self._views[view._helios_tab_id] = view
        page = self._tab_view.append(view)
        page.set_title("New tab")
        self._stack.set_visible_child_name("tabs")
        return view

    def _load(self, view, start: Callable[[], None], on_loaded: Callable[[str], None] | None) -> None:
        """Start a navigation and call ``on_loaded`` once it settles.

        Registered before ``start`` because WebKit reports is-loading
        asynchronously: checking it right after load_uri() reads False.
        """
        if on_loaded is not None:
            fired = []

            def settle(status: str) -> None:
                if not fired:
                    fired.append(status)
                    on_loaded(status)

            def give_up() -> bool:
                waiters = self._waiters.get(view, [])
                if settle in waiters:
                    waiters.remove(settle)
                settle("still loading")
                return False

            self._waiters.setdefault(view, []).append(settle)
            GLib.timeout_add(_LOAD_TIMEOUT_MS, give_up)
        start()

    def _settle(self, view, status: str) -> None:
        for waiter in self._waiters.pop(view, []):
            try:
                waiter(status)
            except Exception:
                _log.exception("browser load waiter failed")

    def _on_load_changed(self, view, event) -> None:
        if event == self._webkit.LoadEvent.FINISHED:
            # A first load in a fresh web process sets the title just after
            # FINISHED; give it a moment so the agent is told what loaded.
            GLib.timeout_add(0 if view.get_title() else 200,
                             lambda: self._settle(view, "loaded") and False)
        self._sync_toolbar()

    def _on_load_failed(self, view, _event, uri, error) -> bool:
        # A navigation superseded by the next one reports CANCELLED; the
        # waiters belong to the navigation that replaced it.
        if not error.matches(self._webkit.network_error_quark(), int(self._webkit.NetworkError.CANCELLED)):
            self._settle(view, f"failed: {error.message}")
        return False  # let WebKit show its error page

    def _on_create(self, view, _action):
        """Links that target a new window open as a tab beside their opener."""
        child = self._add_tab(self._new_view(related=view))
        self._tab_view.set_selected_page(self._tab_view.get_page(child))
        return child

    def _on_view_changed(self, view, pspec) -> None:
        grant = getattr(view, "_helios_grant", None)
        if pspec.name == "uri" and grant and consent_scope(view.get_uri() or "", self._cwd()) != grant:
            # Left the allowed site: coming back later must ask again.
            view._helios_grant = None
        page = self._tab_view.get_page(view)
        if page is not None:
            page.set_title(view.get_title() or view.get_uri() or "New tab")
            page.set_loading(view.is_loading())
        if view is self._selected_view():
            self._sync_toolbar()

    def _on_page_detached(self, _tab_view, page, _position) -> None:
        view = page.get_child()
        self._views.pop(getattr(view, "_helios_tab_id", ""), None)
        self._settle(view, "closed")
        if not self._views:
            self._stack.set_visible_child_name("empty")
        self._sync_toolbar()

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
        self._back.set_sensitive(bool(view and view.can_go_back()))
        self._forward.set_sensitive(bool(view and view.can_go_forward()))
        self._reload.set_sensitive(view is not None)
        self._external.set_sensitive(bool(view and (view.get_uri() or "").startswith(("http", "file", "helios-file"))))
        if not self._address.has_focus():
            self._address.set_text((view.get_uri() or "") if view else "")

    def _go(self, action: str) -> None:
        view = self._selected_view()
        if view is not None:
            {"back": view.go_back, "forward": view.go_forward, "reload": view.reload}[action]()

    def _on_address_activate(self, entry: Gtk.Entry) -> None:
        try:
            url = localize(resolve(entry.get_text(), self._cwd()), self._cwd())
        except TargetError as exc:
            entry.add_css_class("error")
            entry.set_tooltip_text(str(exc))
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
        if view is not None and view.get_uri():
            Gtk.UriLauncher.new(browser_target.delocalize(view.get_uri())).launch(self.get_root(), None, None)

    # ── helpers ─────────────────────────────────────────────────────────

    def _view_for(self, args: dict, reply: Reply):
        tab = args.get("tab")
        view = self._views.get(str(tab)) if tab else self._selected_view()
        if view is None:
            reply({"ok": False, "error": "No such tab; call browser_open first." if tab is None
                   else f"No tab {tab}; call browser_tabs for the open ones."})
        return view

    def _alive(self, view, reply: Reply) -> bool:
        if view is not None and self._views.get(getattr(view, "_helios_tab_id", "")) is view:
            return True
        reply({"ok": False, "error": "The tab was closed."})
        return False

    def _describe(self, view, status: str, cwd: str) -> dict:
        if view is None or self._views.get(getattr(view, "_helios_tab_id", "")) is not view:
            return {"ok": False, "error": "The tab was closed."}
        url, title = view.get_uri() or "", view.get_title() or ""
        if not self._shareable(view, url, cwd):
            # A page the person reached themselves: say where, not what. A
            # helios-file host is a project key, which is itself a secret.
            parts = urlsplit(url)
            url = f"{parts.scheme}://{parts.hostname}/" \
                if parts.hostname and parts.scheme in ("http", "https") else "(not shared)"
            title = "(not shared)"
        return {"ok": True, "tab": view._helios_tab_id, "title": title, "url": url, "status": status}
