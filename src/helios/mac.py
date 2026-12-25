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
    NSApplication,
    NSColor,
    NSSplitViewController,
    NSSplitViewItem,
    NSView,
    NSViewController,
    NSViewHeightSizable,
    NSViewWidthSizable,
    NSVisualEffectBlendingModeBehindWindow,
    NSVisualEffectMaterialUnderWindowBackground,
    NSVisualEffectView,
    NSWindowBelow,
    NSWindowDidChangeOcclusionStateNotification,
    NSWindowDidEndLiveResizeNotification,
    NSWindowDidResizeNotification,
    NSWindowOcclusionStateVisible,
    NSWindowStyleMaskFullScreen,
)
from Foundation import (  # noqa: E402
    NSActivityUserInitiated,
    NSAppleEventManager,
    NSNotificationCenter,
    NSObject,
    NSProcessInfo,
)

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


def badge(count: int) -> None:
    """How many chats wait for an answer, on Helios's icon in the Dock."""
    NSApplication.sharedApplication().dockTile().setBadgeLabel_(str(count) if count else None)


_work = None


def stay_awake(working: bool) -> None:
    """Keep the Mac from falling asleep by itself while an agent works, because
    that would stop the agent too. Closing the lid still puts it to sleep."""
    global _work
    process = NSProcessInfo.processInfo()
    if working and _work is None:
        _work = process.beginActivityWithOptions_reason_(NSActivityUserInitiated, "An agent is working")
    elif _work is not None and not working:
        process.endActivity_(_work)
        _work = None


# GTK 4.22 cuts a window into tiles along its opaque parts. When those change, it
# moves the tiles but refreshes only some of them, and the others show scraps of
# the old picture. When only the size changes, it keeps the old tiles, and the new
# edges stay empty. So: no opaque parts, and new tiles for every new size.
_Layer = objc.lookUpClass("GdkMacosLayer")
objc.createOpaquePointerType("cairo_region_t", b"^{_cairo_region=}")


def _set_opaque_region(view, _region) -> None:
    if isinstance(layer := view.layer(), _Layer):
        layer.setOpaqueRegion_(None)


def _set_bounds(layer, bounds) -> None:
    if layer.bounds().size != bounds.size:
        layer.setOpaqueRegion_(None)  # this is also what asks for new tiles
    objc.super(_Layer, layer).setBounds_(bounds)


objc.classAddMethods(objc.lookUpClass("GdkMacosView"), [
    objc.selector(_set_opaque_region, selector=b"setOpaqueRegion:", signature=b"v@:r^{_cairo_region=}")])
objc.classAddMethods(_Layer, [
    objc.selector(_set_bounds, selector=b"setBounds:", signature=b"v@:{CGRect={CGPoint=dd}{CGSize=dd}}")])


def handle(window: Gtk.Window):
    """The NSWindow behind a GTK window."""
    return objc.objc_object(c_void_p=window.get_surface().get_native_window())


def keep_size(window: Gtk.Window) -> None:
    """Let macOS change the size of the window: tiling, the green button, another app.

    GTK only expects that while someone drags an edge. After any other change it
    goes back to the size it remembers, so tell it the new one before it draws.
    """
    ns = handle(window)

    def resized(_note) -> None:
        if not (ns.inLiveResize() or ns.isZoomed() or ns.styleMask() & NSWindowStyleMaskFullScreen):
            size = ns.contentView().frame().size
            window.set_default_size(round(size.width), round(size.height))

    for name in (NSWindowDidResizeNotification, NSWindowDidEndLiveResizeNotification):
        NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(name, ns, None, resized)


def _side(view: NSView) -> NSViewController:
    controller = NSViewController.alloc().init()
    controller.setView_(view)
    return controller


def dress(window: Gtk.Window) -> None:
    """Put a real, empty macOS window behind the GTK one: a sidebar and the pane
    beside it. macOS draws both as it does in its own apps, in every version and
    with every setting. GTK draws what stands on them; helios.css clears the rest."""
    ns = handle(window)
    content = ns.contentView()
    ns.setBackgroundColor_(NSColor.windowBackgroundColor())
    seen_through = NSVisualEffectView.alloc().init()  # behind the conversation, if that is translucent
    seen_through.setMaterial_(NSVisualEffectMaterialUnderWindowBackground)
    seen_through.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
    split = window.system_split = NSSplitViewController.alloc().init()  # its view does not keep it
    sidebar = NSSplitViewItem.sidebarWithViewController_(_side(NSView.alloc().init()))
    split.addSplitViewItem_(sidebar)
    split.addSplitViewItem_(NSSplitViewItem.splitViewItemWithViewController_(_side(seen_through)))
    back = split.view()
    back.setFrame_(content.bounds())
    back.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
    content.superview().addSubview_positioned_relativeTo_(back, NSWindowBelow, content)

    paned = window.session_split
    column = paned.get_start_child()
    divider = column.get_next_sibling().measure(Gtk.Orientation.HORIZONTAL, -1).natural

    def end_at(width: float) -> float:
        sidebar.setMinimumThickness_(width)
        sidebar.setMaximumThickness_(width)
        back.layoutSubtreeIfNeeded()
        box = split.splitView().arrangedSubviews()[0].frame()
        return box.origin.x + box.size.width

    def follow(*_args) -> None:
        sidebar.setCollapsed_(not column.get_visible())
        seen_through.setHidden_(not window.has_css_class("helios-glass"))
        width = paned.get_position() + divider
        beyond = end_at(width) - width
        if beyond > 0 and column.get_visible():  # macOS 26 adds a margin around the sidebar
            end_at(width - beyond)

    for part, change in ((paned, "position"), (column, "visible"), (window, "css-classes")):
        part.connect(f"notify::{change}", follow)
    follow()

    def match_scheme(style: Adw.StyleManager, _pspec=None) -> None:
        name = NSAppearanceNameDarkAqua if style.get_dark() else NSAppearanceNameAqua
        ns.setAppearance_(NSAppearance.appearanceNamed_(name))

    style = Adw.StyleManager.get_default()
    style.connect("notify::dark", match_scheme)
    match_scheme(style)
    keep_size(window)

    def seen(_note) -> None:  # not behind other windows, on another desktop or a dark screen
        window.set_covered(not ns.occlusionState() & NSWindowOcclusionStateVisible)

    NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
        NSWindowDidChangeOcclusionStateNotification, ns, None, seen)
    seen(None)
