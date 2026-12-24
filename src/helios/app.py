from __future__ import annotations

import importlib.resources

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from helios import APP_ID, APP_NAME, __version__, desktop
from helios.backend import appearance, ui_state
from helios.resources.icons import LAUNCH_ICON_NAME
from helios.widgets import smooth_scroll

if desktop.MAC:
    from helios import mac as native
elif desktop.WINDOWS:
    from helios import windows as native
else:
    native = None


_COLOR_SCHEMES = {
    "auto": Adw.ColorScheme.DEFAULT,
    "light": Adw.ColorScheme.FORCE_LIGHT,
    "dark": Adw.ColorScheme.FORCE_DARK,
}


def register_app_icons(display) -> bool:
    """Register Helios's unpacked package icon directory with this display."""

    if display is None:
        return False
    try:
        icon_dir = importlib.resources.files("helios.resources.icons")
        if not icon_dir.is_dir():
            return False
    except (FileNotFoundError, ModuleNotFoundError):
        return False
    theme = Gtk.IconTheme.get_for_display(display)
    path = str(icon_dir)
    if path not in theme.get_search_path():
        theme.add_search_path(path)
    return theme.has_icon(LAUNCH_ICON_NAME)


def match_system_text(display) -> None:
    """Show 11pt, the base size helios.css is drawn for, at this system's own size."""
    family, pixels = native.TEXT
    settings = Gtk.Settings.get_for_display(display)
    if desktop.WINDOWS:
        pixels *= settings.get_property("gtk-xft-dpi") / 1024 / 96  # its text scale
    settings.set_property("gtk-icon-theme-name", "HeliosWindows" if desktop.WINDOWS else "HeliosYaru")
    settings.set_property("gtk-font-name", f"{family} 11")
    settings.set_property("gtk-xft-dpi", round(pixels * 72 / 11 * 1024))


def apply_color_scheme(value: str) -> None:
    """Apply a saved appearance preference to the default style manager."""
    scheme = _COLOR_SCHEMES[appearance.normalize_scheme(value)]
    Adw.StyleManager.get_default().set_color_scheme(scheme)


#: Window class the translucent-sidebar rules in helios.css hang off.
GLASS_CSS_CLASS = "helios-glass"


def apply_glass(window: Gtk.Widget, value: object) -> bool:
    """Toggle the translucent-sidebar class on `window`. Returns the state set.

    Split out from the widget so the preference can be flipped from the
    settings dialog without rebuilding anything, and so the mapping from stored
    value to class is testable on its own.
    """
    on = appearance.normalize_glass(value)
    if on:
        window.add_css_class(GLASS_CSS_CLASS)
    else:
        window.remove_css_class(GLASS_CSS_CLASS)
    return on


class HeliosApplication(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.connect("activate", self._on_activate)
        # Animated mouse-wheel scrolling in every window this app opens.
        self.connect("window-added", lambda _app, window: smooth_scroll.install(window))
        self._setup_actions()
        self._scheme_watch_id = 0

    # --- lifecycle ---

    def _on_activate(self, _app) -> None:
        self._apply_saved_scheme()
        self._watch_portal_color_scheme()
        self._apply_style()

        window = self.props.active_window
        if window is None:
            from helios.main_window import MAIN_MENU, MainWindow

            window = MainWindow(self)
            if desktop.MAC:
                native.accept_quit()
                self.set_menubar(native.menu_bar(MAIN_MENU))
                for action, _selector, key in native.EDITING:
                    self.set_accels_for_action(action, [key])
            if native is not None:
                window.add_css_class(native.STYLE)
                window.connect("realize", native.dress)
            if desktop.WINDOWS and (bus := self.get_dbus_connection()):
                # A small helper program there: when it ends, Helios and its agents go on.
                bus.set_exit_on_close(False)
        apply_glass(window, ui_state.store().get(appearance.GLASS_UI_STATE_KEY, False))
        window.present()
        # Belt-and-suspenders: re-assert once after the window is up and the
        # portal has had a beat to connect, in case the first apply landed
        # before it was ready (see _watch_portal_color_scheme).
        GLib.timeout_add(1500, self._reapply_saved_scheme_once)

    def _apply_saved_scheme(self) -> None:
        apply_color_scheme(ui_state.store().get(appearance.UI_STATE_KEY, "auto"))

    def _reapply_saved_scheme_once(self) -> bool:
        self._apply_saved_scheme()
        return False  # one-shot

    def _watch_portal_color_scheme(self) -> None:
        """xdg-desktop-portal can be slow or absent at login (it times out on
        this box), so the color scheme set at activate can land *before* the
        portal is ready — the app then comes up light and, for the 'auto'
        (follow-system) setting, never re-establishes the system-follow.
        Re-assert our saved preference whenever portal color-scheme support
        (re)appears, so the theme self-corrects once the portal is up."""
        if self._scheme_watch_id:
            return
        style_manager = Adw.StyleManager.get_default()
        self._scheme_watch_id = style_manager.connect(
            "notify::system-supports-color-schemes",
            lambda *_: self._apply_saved_scheme(),
        )

    # --- notifications ---

    def show_notification(self, nid: str, title: str, body: str, action: str,
                          target: GLib.Variant | None = None, *, urgent: bool = False) -> None:
        """Post a desktop notification. A click on it runs one of the app's actions."""
        if desktop.WINDOWS:
            native.show_notification(nid, title, body, lambda: self.activate_action(action, target))
            return
        note = Gio.Notification.new(title)
        note.set_body(body)
        note.set_default_action_and_target(f"app.{action}", target)
        if urgent:
            note.set_priority(Gio.NotificationPriority.HIGH)
        self.send_notification(nid, note)

    def withdraw_notification(self, nid: str) -> None:
        if desktop.WINDOWS:
            native.withdraw_notification(nid)
        else:
            Gio.Application.withdraw_notification(self, nid)

    # --- styling ---

    def _apply_style(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        register_app_icons(display)
        if native is not None:
            match_system_text(display)
        provider = Gtk.CssProvider()
        try:
            css = importlib.resources.files("helios.resources.style").joinpath(
                "helios.css"
            ).read_text(encoding="utf-8")
        except (FileNotFoundError, ModuleNotFoundError):
            css = ""
        if css:
            provider.load_from_string(css)
            Gtk.StyleContext.add_provider_for_display(
                display,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

    # --- actions ---

    def _setup_actions(self) -> None:
        quit_act = Gio.SimpleAction.new("quit", None)
        quit_act.connect("activate", self._on_quit)
        self.add_action(quit_act)
        self.set_accels_for_action("app.quit", [desktop.accel("<Primary>q")])

        # The Mac's application menu looks for this name.
        prefs_act = Gio.SimpleAction.new("preferences", None)
        prefs_act.connect("activate", self._on_preferences)
        self.add_action(prefs_act)
        self.set_accels_for_action("app.preferences", [desktop.accel("<Primary>comma")])

        about_act = Gio.SimpleAction.new("about", None)
        about_act.connect("activate", self._show_about)
        self.add_action(about_act)

    def _on_preferences(self, *_args) -> None:
        window = self.props.active_window
        if window is not None:
            window.activate_action("win.preferences", None)

    def _on_quit(self, *_args) -> None:
        for window in list(self.get_windows()):
            on_close = getattr(window, "_on_close_request", None)
            if callable(on_close):
                on_close()
            try:
                window.close()
            except Exception:
                pass
        self.quit()

    def _show_about(self, *_args) -> None:
        window = self.props.active_window
        about = Adw.AboutDialog()
        about.set_application_name(APP_NAME)
        about.set_application_icon(APP_ID)
        about.set_developer_name("Spencer Norton")
        about.set_version(__version__)
        about.set_comments("A native desktop app for Claude Code and OpenAI Codex")
        about.set_license_type(Gtk.License.MIT_X11)
        about.set_copyright("© 2026 Spencer Norton")
        about.set_website("https://github.com/spencernorton/helios")
        about.set_issue_url("https://github.com/spencernorton/helios/issues")
        if window is not None:
            about.present(window)
