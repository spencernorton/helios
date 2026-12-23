"""The Mac's menu bar and window material. Loaded only on macOS."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkMacos", "4.0")
from gi.repository import Adw, GdkMacos, Gio, GLib, Gtk  # noqa: E402, F401  GdkMacos types the surface

import objc  # noqa: E402
from AppKit import (  # noqa: E402
    NSAppearance,
    NSAppearanceNameAqua,
    NSAppearanceNameDarkAqua,
    NSViewHeightSizable,
    NSViewWidthSizable,
    NSVisualEffectBlendingModeBehindWindow,
    NSVisualEffectMaterialSidebar,
    NSVisualEffectView,
    NSWindowBelow,
)
from Foundation import NSAppleEventManager, NSObject  # noqa: E402

from helios import desktop  # noqa: E402

#: The system's text: family, and its size in pixels.
TEXT = (desktop.TEXT_FONT, 13)
#: helios.css has the rest of the look under this name.
STYLE = "helios-mac"

#: GTK's editing actions, what AppKit calls them, and their keys. The keys show
#: in the Edit menu, and a web page gets them from there.
EDITING = (
    ("text.undo", "undo:", "<Meta>z"),
    ("text.redo", "redo:", "<Meta><Shift>z"),
    ("clipboard.cut", "cut:", "<Meta>x"),
    ("clipboard.copy", "copy:", "<Meta>c"),
    ("clipboard.paste", "paste:", "<Meta>v"),
    ("selection.select-all", "selectAll:", "<Meta>a"),
)

_MENUS = (
    ("File", (
        (("New Chat", "win.new-chat"), ("New Chat in Folder…", "win.new-chat-folder")),
        (("Search Sessions…", "win.search"), ("Reload Sessions", "win.reload")),
        (("Close Window", "window.close"),),
    )),
    ("Edit", (
        (("Undo", "text.undo"), ("Redo", "text.redo")),
        (("Cut", "clipboard.cut"), ("Copy", "clipboard.copy"),
         ("Paste", "clipboard.paste"), ("Select All", "selection.select-all")),
    )),
    ("View", (
        (("Sessions", "win.toggle-sessions"), ("Workspace Pane", "win.toggle-context"),
         ("Browser", "win.toggle-browser")),
        (("Agent Commands…", "win.agent-commands"), ("Message Box", "win.focus-composer")),
    )),
)


def menu_bar(chat_rows: tuple[tuple[str, str], ...]) -> Gio.Menu:
    """The menu bar. ``chat_rows`` are the menu button's rows on other desktops."""
    bar = Gio.Menu()
    chat = ("Chat", ((("Stop Turn", "win.stop-turn"),), chat_rows))
    for title, sections in (*_MENUS, chat):
        menu = Gio.Menu()
        for rows in sections:
            section = Gio.Menu()
            for label, action in rows:
                section.append(label, action)
            menu.append_section(None, section)
        bar.append_submenu(title, menu)
    windows = Gio.MenuItem.new_submenu("Window", Gio.Menu())
    windows.set_attribute_value("gtk-macos-special", GLib.Variant("s", "window-submenu"))
    bar.append_item(windows)
    return bar


class _Quit(NSObject):
    def quit_reply_(self, _event, _reply):
        Gio.Application.get_default().activate_action("quit", None)


_quit = _Quit.alloc().init()


def accept_quit() -> None:
    """Quit when macOS asks, from the Dock or at logout. GTK does so too, but
    answers that the person cancelled it, and that stops the logout."""
    NSAppleEventManager.sharedAppleEventManager().setEventHandler_andSelector_forEventClass_andEventID_(
        _quit, "quit:reply:", *(int.from_bytes(name) for name in (b"aevt", b"quit")))


def handle(window: Gtk.Window):
    """The NSWindow behind a GTK window."""
    return objc.objc_object(c_void_p=window.get_surface().get_native_window())


def dress(window: Gtk.Window) -> None:
    """Put the system's sidebar material behind the window. helios.css decides
    where it shows. "Reduce transparency" makes it solid by itself."""
    content = handle(window).contentView()
    material = NSVisualEffectView.alloc().initWithFrame_(content.bounds())
    material.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
    material.setMaterial_(NSVisualEffectMaterialSidebar)
    material.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
    content.superview().addSubview_positioned_relativeTo_(material, NSWindowBelow, content)

    def match_scheme(style: Adw.StyleManager, _pspec=None) -> None:
        name = NSAppearanceNameDarkAqua if style.get_dark() else NSAppearanceNameAqua
        handle(window).setAppearance_(NSAppearance.appearanceNamed_(name))

    style = Adw.StyleManager.get_default()
    style.connect("notify::dark", match_scheme)
    match_scheme(style)
