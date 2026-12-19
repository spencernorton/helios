"""Async session-bus monitor for desktop lock and display power-save state.

Uses non-blocking ``Gio.DBusProxy.new_for_bus`` calls with ``DO_NOT_AUTO_START``
so the GTK main loop never stalls and non-GNOME or sandboxed sessions degrade
cleanly to unlocked / display-on defaults.
"""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Gio, GLib

from helios.log import get_logger

_log = get_logger("desktop-idle")

_SCREENSAVER_NAME = "org.gnome.ScreenSaver"
_SCREENSAVER_PATH = "/org/gnome/ScreenSaver"
_SCREENSAVER_IFACE = "org.gnome.ScreenSaver"

_DISPLAY_CONFIG_NAME = "org.gnome.Mutter.DisplayConfig"
_DISPLAY_CONFIG_PATH = "/org/gnome/Mutter/DisplayConfig"
_DISPLAY_CONFIG_IFACE = "org.gnome.Mutter.DisplayConfig"


def _unpack_int(variant: GLib.Variant | None, default: int = 0) -> int:
    if variant is None:
        return default
    try:
        value = variant.unpack()
    except Exception:
        return default
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class DesktopIdleMonitor:
    """Tracks GNOME ScreenSaver lock state and Mutter DisplayConfig PowerSaveMode."""

    def __init__(self, on_change: Callable[[], None]) -> None:
        self._on_change = on_change
        self._locked = False
        self._power_save_mode = 0
        self._started = False
        self._closed = False
        self._cancellable = Gio.Cancellable()
        self._proxies: list[tuple[Gio.DBusProxy, list[int]]] = []

    @property
    def locked(self) -> bool:
        return self._locked

    @property
    def power_save_mode(self) -> int:
        return self._power_save_mode

    @property
    def idle_blanked(self) -> bool:
        return self._locked or self._power_save_mode != 0

    def start(self) -> None:
        if self._started or self._closed:
            return
        self._started = True
        Gio.DBusProxy.new_for_bus(
            Gio.BusType.SESSION,
            Gio.DBusProxyFlags.DO_NOT_AUTO_START | Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES,
            None,
            _SCREENSAVER_NAME,
            _SCREENSAVER_PATH,
            _SCREENSAVER_IFACE,
            self._cancellable,
            self._on_screensaver_ready,
            None,
        )
        Gio.DBusProxy.new_for_bus(
            Gio.BusType.SESSION,
            Gio.DBusProxyFlags.DO_NOT_AUTO_START,
            None,
            _DISPLAY_CONFIG_NAME,
            _DISPLAY_CONFIG_PATH,
            _DISPLAY_CONFIG_IFACE,
            self._cancellable,
            self._on_display_config_ready,
            None,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._cancellable.cancel()
        for proxy, handler_ids in self._proxies:
            for hid in handler_ids:
                try:
                    proxy.disconnect(hid)
                except Exception:
                    pass
        self._proxies.clear()

    def _emit_change(self, *, prev_locked: bool, prev_power: int) -> None:
        if self._closed:
            return
        if self._locked == prev_locked and self._power_save_mode == prev_power:
            return
        self._on_change()

    def _set_locked(self, locked: bool) -> None:
        prev_locked, prev_power = self._locked, self._power_save_mode
        self._locked = bool(locked)
        self._emit_change(prev_locked=prev_locked, prev_power=prev_power)

    def _set_power_save_mode(self, mode: int) -> None:
        prev_locked, prev_power = self._locked, self._power_save_mode
        self._power_save_mode = int(mode)
        self._emit_change(prev_locked=prev_locked, prev_power=prev_power)

    def _on_screensaver_ready(self, _source, result, _user_data) -> None:
        if self._closed:
            return
        try:
            proxy = Gio.DBusProxy.new_for_bus_finish(result)
        except GLib.Error as exc:
            _log.debug("ScreenSaver D-Bus proxy unavailable: %s", exc)
            return
        if self._closed:
            return
        h_sig = proxy.connect("g-signal", self._on_screensaver_signal)
        h_owner = proxy.connect("notify::g-name-owner", self._on_screensaver_owner)
        self._proxies.append((proxy, [h_sig, h_owner]))
        if proxy.get_name_owner() is not None:
            self._query_screensaver_active(proxy)

    def _query_screensaver_active(self, proxy: Gio.DBusProxy) -> None:
        if self._closed:
            return
        proxy.call(
            "GetActive",
            None,
            Gio.DBusCallFlags.NO_AUTO_START,
            -1,
            self._cancellable,
            self._on_get_active_finish,
            None,
        )

    def _on_get_active_finish(self, proxy: Gio.DBusProxy, result, _user_data) -> None:
        if self._closed:
            return
        try:
            reply = proxy.call_finish(result)
            unpacked = reply.unpack()
        except GLib.Error as exc:
            _log.debug("ScreenSaver.GetActive failed: %s", exc)
            return
        if unpacked:
            self._set_locked(bool(unpacked[0]))

    def _on_screensaver_signal(self, _proxy, _sender, signal_name: str, params) -> None:
        if self._closed or signal_name != "ActiveChanged":
            return
        try:
            unpacked = params.unpack()
        except Exception:
            return
        if unpacked:
            self._set_locked(bool(unpacked[0]))

    def _on_screensaver_owner(self, proxy: Gio.DBusProxy, _pspec) -> None:
        if self._closed:
            return
        if proxy.get_name_owner() is None:
            self._set_locked(False)
        else:
            self._query_screensaver_active(proxy)

    def _on_display_config_ready(self, _source, result, _user_data) -> None:
        if self._closed:
            return
        try:
            proxy = Gio.DBusProxy.new_for_bus_finish(result)
        except GLib.Error as exc:
            _log.debug("DisplayConfig D-Bus proxy unavailable: %s", exc)
            return
        if self._closed:
            return
        h_props = proxy.connect("g-properties-changed", self._on_display_props_changed)
        h_owner = proxy.connect("notify::g-name-owner", self._on_display_owner)
        self._proxies.append((proxy, [h_props, h_owner]))
        if proxy.get_name_owner() is not None:
            self._set_power_save_mode(
                _unpack_int(proxy.get_cached_property("PowerSaveMode"), 0)
            )

    def _on_display_props_changed(
        self, _proxy, changed: GLib.Variant, invalidated: list[str]
    ) -> None:
        if self._closed:
            return
        value = changed.lookup_value("PowerSaveMode", None)
        if value is not None:
            self._set_power_save_mode(_unpack_int(value, 0))
        elif "PowerSaveMode" in invalidated:
            self._set_power_save_mode(0)

    def _on_display_owner(self, proxy: Gio.DBusProxy, _pspec) -> None:
        if self._closed:
            return
        if proxy.get_name_owner() is None:
            self._set_power_save_mode(0)
        else:
            self._set_power_save_mode(
                _unpack_int(proxy.get_cached_property("PowerSaveMode"), 0)
            )
