"""WebView2 with WebKitGTK's names (see webkit.py). Loaded only on Windows."""

from __future__ import annotations

import base64
import ctypes
import json
import re
import weakref
from ctypes import WINFUNCTYPE, byref, c_int, c_int64, c_long, c_ulong, c_void_p, c_wchar_p, wintypes
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

from gi.repository import Gdk, Gio, GLib, GObject, Gtk

from helios import windows
from helios.log import get_logger
from helios.webkit import (  # noqa: F401  the panes use these names from the engine
    FileRequest,
    LoadEvent,
    NativeWebView,
    NetworkError,
    NetworkSession,
    PolicyDecisionType,
    ResponseDecision,
    ScriptDialog,
    SnapshotOptions,
    SnapshotRegion,
    UserContentInjectedFrames,
    UserScript,
    UserScriptInjectionTime,
    WebContext,
    network_error,
    network_error_quark,
)

_log = get_logger("webkit")
_WEB_SCHEMES = {"http", "https", "file", "about", "data", "blob"}
_TALLEST_PICTURE = 16_000

# ── COM ──────────────────────────────────────────────────────────────────
#
# A COM object is a pointer to a table of functions. A published table never
# changes, so WebView2's functions are called here by their place in it, as
# listed in WebView2.h of Microsoft's WebView2 SDK.

_loader = ctypes.WinDLL("WebView2Loader.dll")
_ole32 = ctypes.WinDLL("ole32")
_ole32.CoTaskMemFree.argtypes = (c_void_p,)
_shlwapi = ctypes.WinDLL("shlwapi")
_shlwapi.SHCreateMemStream.argtypes = (ctypes.c_char_p, ctypes.c_uint)
_shlwapi.SHCreateMemStream.restype = c_void_p
_user32 = ctypes.WinDLL("user32")
_user32.CreateWindowExW.argtypes = (
    wintypes.DWORD, c_wchar_p, c_wchar_p, wintypes.DWORD, c_int, c_int, c_int, c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, c_void_p)
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.SetParent.argtypes = (wintypes.HWND, wintypes.HWND)
_user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, c_int, c_int, c_int, c_int, wintypes.UINT)
_user32.ShowWindow.argtypes = (wintypes.HWND, c_int)
_user32.DestroyWindow.argtypes = (wintypes.HWND,)
_user32.SetFocus.argtypes = (wintypes.HWND,)
_user32.GetKeyState.restype = ctypes.c_short
_WS_CHILD, _WS_POPUP, _WS_CLIP = 0x40000000, 0x80000000, 0x06000000

_ENVIRONMENT10 = "ee0eb9df-6f12-46ce-b53f-3f47b9c928e0"
_WEBVIEW2_4 = "20d02d59-6df2-42dc-bd06-f98a694b1302"
_COMPLETED2 = "fdf8b738-ee1e-4db2-a329-8d7d7b74d792"
_UNKNOWN = "00000000-0000-0000-c000-000000000046"


def _guid(text: str) -> bytes:
    from uuid import UUID

    return UUID(text).bytes_le


class _Com:
    """A COM object. ``thing(5, "x")`` calls the function in place 5."""

    def __init__(self, pointer: int, *, keep: bool = False) -> None:
        # ctypes passes the second one. A call gets this object, not its pointer: it
        # keeps the object until it is over, also one that was made for it.
        self.pointer = self._as_parameter_ = c_void_p(pointer)
        if keep:  # borrowed from an event, which lets go of it afterwards
            self._function(1, c_ulong)(self.pointer)

    def _function(self, place: int, result, *kinds):
        table = ctypes.cast(self.pointer, ctypes.POINTER(ctypes.POINTER(c_void_p)))[0]
        return WINFUNCTYPE(result, c_void_p, *kinds)(table[place])

    def __call__(self, place: int, *args) -> None:
        kinds = [c_wchar_p if isinstance(a, str) else c_int if isinstance(a, int)
                 else type(a) if isinstance(a, ctypes._SimpleCData | ctypes.Structure) else c_void_p
                 for a in args]
        self._function(place, ctypes.HRESULT, *kinds)(self.pointer, *args)

    def get(self, place: int, kind=c_int):
        value = kind()
        self(place, byref(value))
        return value.value

    def text(self, place: int) -> str:
        pointer = self.get(place, c_void_p)
        text = ctypes.wstring_at(pointer) if pointer else ""
        _ole32.CoTaskMemFree(pointer)
        return text

    def thing(self, place: int, *args) -> _Com:
        pointer = c_void_p()
        self(place, *args, byref(pointer))
        return _Com(pointer.value)

    def newer(self, interface: str) -> _Com:
        """The same object with the functions of a later interface."""
        pointer = c_void_p()
        self(0, _guid(interface), byref(pointer))
        return _Com(pointer.value)

    def on(self, place: int, call) -> None:
        """Listen to an event. ``call`` gets its arguments."""
        self(place, _handler(lambda _sender, args: call(_Com(args, keep=True) if args else None)),
             byref(c_int64()))

    def __del__(self) -> None:
        if self.pointer:
            self._function(2, c_ulong)(self.pointer)


#: Our own COM objects by address: [times it is held, what to call, its memory].
_held: dict[int, list] = {}


@WINFUNCTYPE(c_long, c_void_p, c_void_p, ctypes.POINTER(c_void_p))
def _query(this, interface, out):
    if ctypes.string_at(interface, 16) != _guid(_UNKNOWN):
        out[0] = None
        return -2147467262  # E_NOINTERFACE
    out[0] = this
    _add(this)
    return 0


@WINFUNCTYPE(c_ulong, c_void_p)
def _add(this):
    _held[this][0] += 1
    return _held[this][0]


@WINFUNCTYPE(c_ulong, c_void_p)
def _release(this):
    _held[this][0] -= 1
    left = _held[this][0]
    if not left:
        # Not at once: this may run inside the very call that is stored here.
        GLib.idle_add(lambda: _held.pop(this, None) and False)
    return left


@WINFUNCTYPE(c_long, c_void_p, c_void_p, c_void_p)
def _invoke(this, first, second):
    try:
        _held[this][1](first, second)
    except Exception:
        _log.exception("a web view callback failed")
    return 0


_HANDLER = (c_void_p * 4)(*(ctypes.cast(f, c_void_p) for f in (_query, _add, _release, _invoke)))


def _handler(call) -> c_void_p:
    """A COM object that runs ``call`` with the two values WebView2 passes it."""
    memory = (c_void_p * 1)(ctypes.addressof(_HANDLER))
    address = ctypes.addressof(memory)
    _held[address] = [0, call, memory]
    return c_void_p(address)


def _failed(code) -> bool:
    return bool((code or 0) & 0x80000000)


# ── the shared browser ───────────────────────────────────────────────────

_loader.GetAvailableCoreWebView2BrowserVersionString.restype = ctypes.HRESULT
_version = c_void_p()
_loader.GetAvailableCoreWebView2BrowserVersionString(None, byref(_version))  # raises OSError if missing
_ole32.CoTaskMemFree(_version)
_loader.CreateCoreWebView2EnvironmentWithOptions.restype = ctypes.HRESULT
_loader.CreateCoreWebView2EnvironmentWithOptions.argtypes = (c_wchar_p, c_wchar_p, c_void_p, c_void_p)

#: Profile folder -> its browser, or the views that wait for it.
_browsers: dict[str, _Com | list] = {}
_parking = _user32.CreateWindowExW(0, "Static", None, _WS_POPUP, 0, 0, 800, 600, None, None, None, None)


def _with_browser(folder: str, call) -> None:
    """Run ``call(browser)`` once the browser for this profile has started, or
    ``call(None)`` when it cannot."""
    browser = _browsers.get(folder)
    if isinstance(browser, _Com):
        call(browser)
        return
    if browser is not None:
        browser.append(call)
        return
    waiting = _browsers[folder] = [call]

    def started(code, pointer) -> None:
        browser = None if _failed(code) or not pointer else _Com(pointer, keep=True)
        if browser is None:
            _log.warning("WebView2 did not start: %#x", (code or 0) & 0xFFFFFFFF)
            del _browsers[folder]
        else:
            _browsers[folder] = browser
        for waiter in waiting:
            waiter(browser)

    _loader.CreateCoreWebView2EnvironmentWithOptions(None, folder, None, _handler(started))


# Files of a chat's folder have addresses of a scheme of Helios's own. WebView2
# shows them as a site that exists only here: names under .localhost never leave
# the computer, and every request for one is answered by the scheme's handler.


def _outside(uri: str, schemes) -> str:
    """The address WebView2 uses for one of ours."""
    scheme, colon, rest = uri.partition("://")
    if not colon or scheme.lower() not in schemes:
        return uri
    host, slash, path = rest.partition("/")
    return f"http://{host}.{scheme.lower()}.localhost{slash}{path}"


def _inside(text: str, schemes) -> str:
    """An address, or a page's answer, with ours in place of the ones WebView2 uses."""
    for scheme in schemes:
        text = re.sub(rf"\bhttp://([^\s/\"'<>]+)\.{scheme}\.localhost(?![\w.:-])", rf"{scheme}://\1", text)
    return text


# ── the view ─────────────────────────────────────────────────────────────


class _Page:
    """The native half of a view, closed when the view is gone."""

    def __init__(self) -> None:
        self.box = _user32.CreateWindowExW(
            0, "Static", None, _WS_CHILD | _WS_CLIP, 0, 0, 800, 600, _parking, None, None, None)
        self.controller: _Com | None = None
        self.web: _Com | None = None

    def close(self) -> None:
        if self.controller is not None:
            self.controller(24)
        self.controller = self.web = None
        _user32.DestroyWindow(self.box)


class WebView(NativeWebView):
    __gtype_name__ = "HeliosWindowsWebView"

    def __init__(self, web_context=None, network_session=None, related_view=None) -> None:
        super().__init__()
        self._schemes = related_view._schemes if related_view is not None else (
            web_context.schemes if web_context is not None else {})
        self._folder = related_view._folder if related_view is not None else (
            network_session.data if network_session is not None else "")
        self._history: list[str] = []
        self._entry = 0
        self._has_keys = False
        self._waiting: list = []
        self._page = page = _Page()
        weakref.finalize(self, GLib.idle_add, page.close)  # Python may notice in any thread
        me = weakref.ref(self)
        private = not self._folder

        def created(code, pointer) -> None:
            if (view := me()) is None:
                return
            if _failed(code) or not pointer:
                view.emit("load-changed", LoadEvent.STARTED)
                view.emit("load-failed", LoadEvent.STARTED, view.get_uri(),
                          network_error("The browser could not start."))
                return
            page.controller = _Com(pointer, keep=True)
            page.web = page.controller.thing(25)
            view._set_up()
            waiting, view._waiting = view._waiting, []
            for call in waiting:
                call()

        def create(browser: _Com | None) -> None:
            if me() is None:
                return
            if browser is None:
                created(None, None)
                return
            newer = browser.newer(_ENVIRONMENT10)
            options = newer.thing(20)
            options(6, private)
            newer(21, c_void_p(page.box), options, _handler(created))

        _with_browser(self._folder or str(GLib.get_user_cache_dir()) + "\\helios\\previews", create)

    def _when_ready(self, call) -> None:
        if self._page.web is not None:
            call()
        else:
            self._waiting.append(call)

    def _set_up(self) -> None:
        web, controller, me = self._page.web, self._page.controller, weakref.ref(self)

        def listen(thing: _Com, place: int, call) -> None:
            thing.on(place, lambda args: (view := me()) and call(view, args))

        settings = web.thing(3)
        settings(8, 0)  # script dialogs come to Helios
        settings(10, 0)  # no address in a corner while the pointer is on a link
        settings(20, 0)  # the pane shows its own message for a failed page
        listen(web, 7, WebView._on_starting)
        listen(web, 9, WebView._on_content)
        listen(web, 11, WebView._on_moved)
        listen(web, 13, WebView._on_moved)
        listen(web, 15, WebView._on_completed)
        listen(web, 21, WebView._on_dialog_opening)
        listen(web, 23, lambda _view, args: args(7, 2))  # camera, location and so on: no
        listen(web, 25, WebView._on_process_failed)
        listen(web, 44, WebView._on_new_window)
        listen(web, 46, WebView._on_title)
        listen(web, 55, WebView._on_request)
        listen(web.newer(_WEBVIEW2_4), 75, WebView._on_download)
        listen(controller, 13, WebView._on_leave)
        listen(controller, 15, WebView._on_keys_taken)
        listen(controller, 17, lambda view, _args: setattr(view, "_has_keys", False))
        listen(controller, 19, WebView._on_shortcut)
        for scheme in self._schemes:
            web(57, f"http://*.{scheme}.localhost/*", 0)

    # What WebView2 reports.

    def _on_starting(self, args: _Com) -> None:
        uri = args.text(3)
        if urlsplit(uri).scheme.lower() not in _WEB_SCHEMES:
            args(8, 1)  # Windows would open it in whatever app claims the scheme
            return
        self._set("uri", _inside(uri, self._schemes))
        self._set("is-loading", True)
        self._set("estimated-load-progress", 0.1)
        self.emit("load-changed", LoadEvent.REDIRECTED if args.get(5) else LoadEvent.STARTED)

    def _on_content(self, _args) -> None:
        self._read_address()
        self._set("estimated-load-progress", 0.6)
        self.emit("load-changed", LoadEvent.COMMITTED)

    def _read_address(self) -> None:
        self._set("uri", _inside(self._page.web.text(4), self._schemes))

    def _on_moved(self, _args) -> None:
        def moved() -> None:
            self._read_address()
            self.notify("uri")  # the pane's back and forward buttons

        self._learn_history(moved)

    def _learn_history(self, then) -> None:
        """What the pane does after ``then`` can depend on where "back" leads."""
        def done(result, _error) -> None:
            if result is not None:
                self._history = [_inside(e["url"], self._schemes) for e in result["entries"]]
                self._entry = result["currentIndex"]
            then()

        self._ask_page("Page.getNavigationHistory", {}, done)

    def _on_title(self, _args) -> None:
        title, address = self._page.web.text(48), self._page.web.text(4)
        # WebView2 calls a page without a title by its address.
        unnamed = title in (address, unquote(address).partition("://")[2].rstrip("/"))
        self._set("title", "" if unnamed else title)

    def _on_completed(self, args: _Com) -> None:
        self._read_address()
        self._on_title(None)
        self._set("is-loading", False)
        self._set("estimated-load-progress", 1.0)
        status = args.newer(_COMPLETED2).get(6)
        if status:
            self.emit("decide-policy", ResponseDecision(status, True), PolicyDecisionType.RESPONSE)
        elif not args.get(3):
            code = args.get(4)
            self.emit("load-failed", LoadEvent.FINISHED, self.get_uri(), network_error(
                _PROBLEMS.get(code, "The page could not be loaded."), cancelled=code in (9, 14)))
        self._learn_history(lambda: self.emit("load-changed", LoadEvent.FINISHED))

    def _on_dialog_opening(self, args: _Com) -> None:
        kind = args.get(4)
        if kind == 3:  # the page would like to keep the person from leaving
            args(6)
            return
        dialog = ScriptDialog(("alert", "confirm", "prompt")[kind], args.text(5), args.text(7))
        self.emit("script-dialog", dialog)
        if isinstance(dialog.answer, str):
            args(9, dialog.answer)
        if dialog.answer not in (None, False):
            args(6)

    def _on_process_failed(self, args: _Com) -> None:
        kind = args.get(3)
        if kind == 0:
            _browsers.pop(self._folder, None)  # new tabs start another browser
        if kind in (0, 1):  # the browser or the page, not a helper
            self.emit("web-process-terminated", SimpleNamespace(value_nick="crashed"))

    def _on_new_window(self, args: _Com) -> None:
        args(6, 1)
        if not args.get(8):  # nobody clicked
            return
        child = self.emit("create", None)
        if child is None:
            return
        wait = args.thing(9)

        def ready() -> None:
            args(4, child._page.web)
            wait(3)

        child._when_ready(ready)

    def _on_download(self, args: _Com) -> None:
        args(5, 1)
        args(9, 1)
        self.emit("decide-policy", ResponseDecision(200, False), PolicyDecisionType.RESPONSE)

    def _on_request(self, args: _Com) -> None:
        uri = _inside(args.thing(3).text(3), self._schemes)
        serve = self._schemes.get(urlsplit(uri).scheme)
        if serve is None:
            return
        wait = args.thing(6)

        def answer(data: bytes, mime: str, error: GLib.Error | None) -> None:
            # Agent-written reports often leave the charset out.
            if mime == "text/html" and b"charset" not in data[:1024].lower():
                mime += "; charset=utf-8"
            stream = _Com(_shlwapi.SHCreateMemStream(data, len(data)))
            browser = _browsers[self._folder]
            args(5, browser.thing(
                4, stream, 404 if error is not None else 200,
                "Not Found" if error is not None else "OK",
                "" if error is not None else f"Content-Type: {mime}"))
            wait(3)

        serve(FileRequest(self, uri, answer))

    # Loading.

    def load_uri(self, uri: str) -> None:
        def go() -> None:
            try:
                self._page.web(5, _outside(uri, self._schemes))
            except OSError:
                self.emit("load-changed", LoadEvent.STARTED)
                self.emit("load-failed", LoadEvent.STARTED, uri, network_error("This address is not valid."))

        self._when_ready(go)

    def load_html(self, html: str, _base: str | None) -> None:
        self._when_ready(lambda: self._page.web(6, html))

    def reload(self) -> None:
        self._when_ready(lambda: self._page.web(31))

    def stop_loading(self) -> None:
        if self._page.web is not None:
            self._page.web(43)

    def can_go_back(self) -> bool:
        return self._page.web is not None and bool(self._page.web.get(38))

    def can_go_forward(self) -> bool:
        return self._page.web is not None and bool(self._page.web.get(39))

    def go_back(self) -> None:
        self._page.web(40)

    def go_forward(self) -> None:
        self._page.web(41)

    def get_back_forward_list(self):
        def entry(place: int):
            known = 0 <= place < len(self._history)
            # An unknown address is not one the person has allowed.
            return SimpleNamespace(get_uri=lambda: self._history[place] if known else "")

        return SimpleNamespace(get_back_item=lambda: entry(self._entry - 1),
                               get_forward_item=lambda: entry(self._entry + 1))

    # Scripts and pictures.

    def _ask_page(self, method: str, values: dict, call) -> None:
        """Use the DevTools protocol. ``call`` gets a result or an error."""
        def done(code, text) -> None:
            result = json.loads(ctypes.wstring_at(text)) if text else {}
            if _failed(code):
                call(None, str(result.get("message") or "The page did not answer."))
            else:
                call(result, None)

        def ask() -> None:
            try:
                self._page.web(36, method, json.dumps(values), _handler(done))
            except OSError as exc:  # the browser is gone
                call(None, str(exc))

        self._when_ready(ask)

    def add_script(self, script: UserScript) -> None:
        source = "if (window.top === window) {" + script.source + "\n}"
        self._when_ready(lambda: self._page.web(27, source, _handler(lambda *_: None)))

    def evaluate_javascript(self, script, _length, world, _source, _cancellable, callback) -> None:
        def answered(result, error) -> None:
            if callback is None:
                return
            if error is None and (problem := result.get("exceptionDetails")):
                error = str((problem.get("exception") or {}).get("description") or problem.get("text"))
            callback(self, ("", error) if error else (
                _inside(str(result["result"].get("value")), self._schemes), None))

        def evaluate(place: dict) -> None:
            # The click of an agent counts as one, as it does on Linux and on a Mac.
            self._ask_page("Runtime.evaluate", {
                "expression": script, "returnByValue": True, "userGesture": True, **place}, answered)

        def in_world(result, error) -> None:
            if error is not None:
                answered(None, error)
                return
            self._ask_page(
                "Page.createIsolatedWorld", {"frameId": result["frameTree"]["frame"]["id"], "worldName": world},
                lambda made, error: answered(None, error) if error is not None
                else evaluate({"contextId": made["executionContextId"]}))

        if world:
            self._ask_page("Page.getFrameTree", {}, in_world)
        else:
            evaluate({})

    def get_snapshot(self, region, _options, _cancellable, callback) -> None:
        def taken(result, error) -> None:
            if not self._placed:
                self._show_page(False)
            callback(self, (base64.b64decode(result["data"]) if error is None else b"", error))

        def shoot(size=None, _error=None) -> None:
            area = {}
            if size is not None:
                area = {"captureBeyondViewport": True, "clip": {
                    "x": 0, "y": 0, "scale": 1, "width": size["cssLayoutViewport"]["clientWidth"],
                    "height": min(_TALLEST_PICTURE, size["cssContentSize"]["height"])}}
            self._ask_page("Page.captureScreenshot", {"format": "png", **area}, taken)

        self._when_ready(lambda: self._show_page(True))  # a hidden page is not drawn
        if region is SnapshotRegion.FULL_DOCUMENT:
            self._ask_page("Page.getLayoutMetrics", {}, shoot)
        else:
            shoot()

    # Where the page goes.

    def _show_page(self, on: bool) -> None:
        if self._page.controller is not None:
            self._page.controller(4, on)

    def _place(self, window, shown: tuple, page: tuple) -> None:
        scale = window.get_surface().get_scale()
        x, y, width, height = (round(side * scale) for side in shown)
        left, top, page_width, page_height = (round(side * scale) for side in page)
        _user32.SetParent(self._page.box, windows.handle(window))
        _user32.SetWindowPos(self._page.box, None, x, y, width, height, 0x0050)  # shown, not active

        def fit() -> None:
            if self._placed:
                self._page.controller(6, wintypes.RECT(left, top, left + page_width, top + page_height))
                self._show_page(True)

        self._when_ready(fit)

    def _hide(self) -> None:
        self._take_keys(False)
        _user32.ShowWindow(self._page.box, 0)
        _user32.SetParent(self._page.box, _parking)
        self._show_page(False)

    # Keys. WebView2 has a window of its own, so Windows gives the keys either to
    # the page or to GTK, and each has to be told when they move.

    def _take_keys(self, on: bool) -> None:
        window = self.get_root()
        if window is None:
            return
        if on and not self._has_keys and self._placed:
            self._when_ready(lambda: self._page.controller(12, 0))
        elif not on and self._has_keys:
            self._has_keys = False
            _user32.SetFocus(windows.handle(window))

    def _on_keys_taken(self, _args) -> None:
        self._has_keys = True
        self.grab_focus()

    def _on_leave(self, args: _Com) -> None:
        """Tab went past the last link of the page, or Shift+Tab past the first."""
        args(5, 1)
        self._take_keys(False)
        self.get_root().child_focus(
            Gtk.DirectionType.TAB_BACKWARD if args.get(3) == 2 else Gtk.DirectionType.TAB_FORWARD)

    def _on_shortcut(self, args: _Com) -> None:
        """Helios's own shortcuts also work while a page has the keys."""
        app = Gtk.Application.get_default()
        if args.get(3) not in (0, 2) or app is None:
            return
        held = [_user32.GetKeyState(key) < 0 for key in (0x10, 0x11, 0x12)]
        state = Gdk.ModifierType(0)
        for down, mask in zip(held, (Gdk.ModifierType.SHIFT_MASK, Gdk.ModifierType.CONTROL_MASK,
                                     Gdk.ModifierType.ALT_MASK)):
            state |= mask if down else Gdk.ModifierType(0)
        code = args.get(4)
        if 0x70 <= code <= 0x87:
            key = Gdk.KEY_F1 + code - 0x70
        elif character := _user32.MapVirtualKeyW(code, 2) & 0xFFFF:
            key = Gdk.unicode_to_keyval(ord(chr(character).lower()))
        else:
            return  # Ctrl by itself, for example
        for name in app.get_actions_for_accel(Gtk.accelerator_name(key, state)):
            args(8, 1)
            _ok, action, target = Gio.Action.parse_detailed_name(name)
            GLib.idle_add(lambda: self.activate_action(action, target) and False)
            return


_PROBLEMS = {
    1: "The certificate is for another site.", 2: "The certificate has expired.",
    4: "The certificate was withdrawn.", 5: "The certificate is not valid.",
    6: "The server cannot be reached.", 7: "The server took too long to answer.",
    8: "The server's answer was not valid.", 10: "The connection was closed.",
    11: "This computer is offline.", 12: "The server refused the connection.",
    13: "The server's name was not found.",
}
GObject.type_ensure(WebView)
