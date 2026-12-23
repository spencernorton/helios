"""The web engine behind the browser pane and HTML previews.

Linux uses WebKitGTK. macOS and Windows bring a web view of their own (WKWebView
and WebView2), and `webkit_mac.py` and `webkit_windows.py` give them WebKitGTK's
names and signals, so the panes have one code path.

Those are native views on top of GTK's drawing. The widget here only keeps the
place: after each frame GTK paints, the native view moves to where the widget
is. GTK cannot draw above it, so a picture of the page stands in while an
in-window dialog is open.
"""

from __future__ import annotations

import enum
from types import SimpleNamespace
from urllib.parse import urlsplit

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

from helios.desktop import MAC, WINDOWS  # noqa: E402
from helios.log import get_logger  # noqa: E402

_log = get_logger("webkit")


def load():
    """The engine module, or None when this computer has no web view."""
    try:
        if MAC:
            from helios import webkit_mac as engine
        elif WINDOWS:
            from helios import webkit_windows as engine
        else:
            gi.require_version("WebKit", "6.0")
            from gi.repository import WebKit as engine
    except (ImportError, ValueError, OSError) as exc:
        _log.info("no web engine: %s", exc)
        return None
    return engine


# ── WebKitGTK's names ────────────────────────────────────────────────────

LoadEvent = enum.Enum("LoadEvent", "STARTED REDIRECTED COMMITTED FINISHED")
PolicyDecisionType = enum.Enum("PolicyDecisionType", "NAVIGATION_ACTION NEW_WINDOW_ACTION RESPONSE")
SnapshotRegion = enum.Enum("SnapshotRegion", "VISIBLE FULL_DOCUMENT")
SnapshotOptions = enum.Enum("SnapshotOptions", "NONE")
UserContentInjectedFrames = enum.Enum("UserContentInjectedFrames", "ALL_FRAMES TOP_FRAME")
UserScriptInjectionTime = enum.Enum("UserScriptInjectionTime", "START END")
NetworkError = enum.IntEnum("NetworkError", {"FAILED": 399, "CANCELLED": 302})


def network_error_quark() -> int:
    return GLib.quark_from_string("helios-network-error")


def network_error(message: str, *, cancelled: bool = False) -> GLib.Error:
    code = NetworkError.CANCELLED if cancelled else NetworkError.FAILED
    return GLib.Error.new_literal(network_error_quark(), message, int(code))


class UserScript(SimpleNamespace):
    @classmethod
    def new(cls, source, _frames, _time, _allow, _block):
        return cls(source=source)


class ScriptDialog:
    """An alert, confirm or prompt. ``answer`` is what the page gets back."""

    def __init__(self, kind: str, message: str, default: str = "") -> None:
        self.kind, self.message, self.default = kind, message, default
        self.answer: bool | str | None = None

    def get_message(self) -> str:
        return self.message

    def get_dialog_type(self):
        return SimpleNamespace(value_nick=self.kind)

    def confirm_set_confirmed(self, confirmed: bool) -> None:
        self.answer = confirmed

    def prompt_get_default_text(self) -> str:
        return self.default

    def prompt_set_text(self, text: str) -> None:
        self.answer = text


class ResponseDecision:
    """The main page's response, before its content is shown."""

    def __init__(self, status: int, showable: bool) -> None:
        self.status, self.showable = status, showable
        self.ignored = False

    def is_main_frame_main_resource(self) -> bool:
        return True

    def get_response(self):
        return SimpleNamespace(get_status_code=lambda: self.status)

    def is_mime_type_supported(self) -> bool:
        return self.showable

    def ignore(self) -> None:
        self.ignored = True


class FileRequest:
    """One request for a registered address scheme."""

    def __init__(self, view, uri: str, answer) -> None:
        self._view, self._uri, self._answer = view, uri, answer

    def get_uri(self) -> str:
        return self._uri

    def get_path(self) -> str:
        return urlsplit(self._uri).path

    def get_web_view(self):
        return self._view

    def finish(self, stream: Gio.InputStream, length: int, mime: str) -> None:
        self._answer(stream.read_bytes(length).get_data() if length else b"", mime, None)

    def finish_error(self, error: GLib.Error) -> None:
        self._answer(b"", "", error)


class WebContext:
    def __init__(self) -> None:
        self.schemes: dict[str, object] = {}

    @classmethod
    def new(cls):
        return cls()

    def register_uri_scheme(self, scheme: str, serve) -> None:
        def answer(request: FileRequest) -> None:
            try:
                serve(request)
            except Exception as exc:  # on a Mac it would end the app
                _log.exception("could not answer a page")
                request.finish_error(network_error(str(exc)))

        self.schemes[scheme] = answer


class NetworkSession:
    def __init__(self, data: str = "", cache: str = "") -> None:
        self.data, self.cache = data, cache

    @classmethod
    def new(cls, data: str, cache: str):
        return cls(data, cache)

    def set_itp_enabled(self, _enabled: bool) -> None:
        """Both engines limit tracking by themselves."""


class _Settings:
    """Settings both engines already have the way Helios wants them."""

    def set_enable_developer_extras(self, _on: bool) -> None: ...
    def set_default_charset(self, _name: str) -> None: ...
    def set_enable_javascript(self, _on: bool) -> None: ...


# ── the widget ───────────────────────────────────────────────────────────


class NativeWebView(Gtk.Widget):
    """The engine-independent half of a web view.

    An engine sets its state with :meth:`_set`, and fills in the methods that
    raise NotImplementedError.
    """

    __gtype_name__ = "HeliosNativeWebView"
    __gproperties__ = {
        "title": (str, "", "", "", GObject.ParamFlags.READABLE),
        "uri": (str, "", "", "", GObject.ParamFlags.READABLE),
        "is-loading": (bool, "", "", False, GObject.ParamFlags.READABLE),
        "estimated-load-progress": (float, "", "", 0, 1, 0, GObject.ParamFlags.READABLE),
    }
    _HANDLED = (GObject.SignalFlags.RUN_LAST, bool)
    __gsignals__ = {
        "load-changed": (GObject.SignalFlags.RUN_LAST, None, (object,)),
        "load-failed": (*_HANDLED, (object, str, object), GObject.signal_accumulator_true_handled),
        "decide-policy": (*_HANDLED, (object, object), GObject.signal_accumulator_true_handled),
        "script-dialog": (*_HANDLED, (object,), GObject.signal_accumulator_true_handled),
        "create": (GObject.SignalFlags.RUN_LAST, object, (object,)),
        "web-process-terminated": (GObject.SignalFlags.RUN_LAST, None, (object,)),
    }

    def __init__(self) -> None:
        super().__init__(focusable=True)
        self._state = {"title": "", "uri": "", "is-loading": False, "estimated-load-progress": 0.0}
        self._clock: tuple | None = None
        self._placed: object = None
        self._still: Gdk.Paintable | None = None

    # What the panes read.

    def do_get_property(self, prop):
        return self._state[prop.name]

    def _set(self, name: str, value) -> None:
        if self._state[name] != value:
            self._state[name] = value
            self.notify(name)

    def get_title(self) -> str:
        return self._state["title"]

    def get_uri(self) -> str:
        return self._state["uri"]

    def is_loading(self) -> bool:
        return self._state["is-loading"]

    def get_estimated_load_progress(self) -> float:
        return self._state["estimated-load-progress"]

    def get_settings(self) -> _Settings:
        return _Settings()

    def get_user_content_manager(self):
        return self

    def evaluate_javascript_finish(self, result) -> SimpleNamespace:
        value, error = result
        if error is not None:
            raise network_error(error)
        return SimpleNamespace(to_string=lambda: value if isinstance(value, str) else str(value))

    def get_snapshot_finish(self, result) -> Gdk.Texture:
        png, error = result
        if error is not None:
            raise network_error(error)
        return Gdk.Texture.new_from_bytes(GLib.Bytes.new(png))

    # Where the page goes.

    def _under_dialog(self) -> bool:
        window = self.get_root()
        return isinstance(window, Adw.ApplicationWindow) and window.get_visible_dialog() is not None

    # Not signals: connected to itself, a closed page would run on until Python
    # next looks for cycles.
    def do_map(self) -> None:
        Gtk.Widget.do_map(self)
        clock = self.get_frame_clock()
        window = self.get_root()
        self._clock = (clock, clock.connect("after-paint", self._follow))
        self._dialogs = (
            window, window.connect("notify::visible-dialog", self._on_dialog)
        ) if isinstance(window, Adw.ApplicationWindow) else None
        # Not a focus controller: that also reports a page taking the keys as a loss.
        self._focus = window, window.connect(
            "notify::focus-widget", lambda *_: self._take_keys(window.get_focus() is self))
        self._still = Gdk.Paintable.new_empty(1, 1) if self._under_dialog() else None
        self.queue_draw()

    def do_unmap(self) -> None:
        for source in (self._clock, self._dialogs, self._focus):
            if source is not None:
                source[0].disconnect(source[1])
        self._clock = self._dialogs = self._focus = self._placed = None
        self._hide()
        Gtk.Widget.do_unmap(self)

    def _on_dialog(self, *_args) -> None:
        if self._under_dialog():
            self.get_snapshot(SnapshotRegion.VISIBLE, SnapshotOptions.NONE, None, self._cover)
            # A page that hangs never sends its picture.
            GLib.timeout_add(500, self._cover, self, (b"", "too late"))
        else:
            self._still = self._placed = None
            self.queue_draw()

    def _cover(self, _view, result) -> None:
        """Stand a picture in for the page while a dialog is over it."""
        if not self._under_dialog():
            return
        try:
            self._still = self.get_snapshot_finish(result)
        except GLib.Error:
            self._still = self._still or Gdk.Paintable.new_empty(1, 1)
        self._hide()
        self.queue_draw()

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        if self._still is not None:
            self._still.snapshot(snapshot, self.get_width(), self.get_height())

    def _follow(self, *_args) -> None:
        window = self.get_root()
        if self._still is not None or window is None:
            return
        found, box = self.compute_bounds(window)
        shown = box
        parent = self.get_parent()
        while found and parent is not None:
            if parent.get_overflow() == Gtk.Overflow.HIDDEN:
                _ok, area = parent.compute_bounds(window)
                found, shown = shown.intersection(area)
            parent = parent.get_parent()
        x, y = window.get_surface_transform()
        place = found and (
            (shown.get_x() + x, shown.get_y() + y, shown.get_width(), shown.get_height()),
            (box.get_x() - shown.get_x(), box.get_y() - shown.get_y(), box.get_width(), box.get_height()),
        )
        if place != self._placed:
            self._placed = place
            if place:
                self._place(window, *place)
            else:
                self._hide()

    # What an engine fills in.

    def _place(self, window, shown: tuple, page: tuple) -> None:
        """Show the part ``shown`` of the window, holding the page at ``page`` inside it."""
        raise NotImplementedError

    def _hide(self) -> None:
        raise NotImplementedError

    def _take_keys(self, on: bool) -> None:
        raise NotImplementedError

    def get_snapshot(self, region, options, cancellable, callback) -> None:
        raise NotImplementedError
