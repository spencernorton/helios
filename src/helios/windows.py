"""The Windows window and the hidden console. Loaded only on Windows."""

from __future__ import annotations

import atexit
import ctypes
import os
import subprocess
import threading
from ctypes import wintypes

import gi

# Before any window exists: PyGObject keeps the first class it makes for a type,
# and without this the one for a window would lack what is asked for below.
gi.require_version("GdkWin32", "4.0")
from gi.repository import GdkWin32, Gio, GLib  # noqa: E402

from helios import desktop  # noqa: E402

#: The system's text: family, and its size in pixels.
TEXT = (desktop.TEXT_FONT, 14)
#: helios.css has the rest of the look under this name.
STYLE = "helios-windows"

_user32 = ctypes.WinDLL("user32")
_user32.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)
_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.SetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
_CLIP_CHILDREN = 0x02000000

# A second start only tells the first one to show its window. Windows accepts that
# if the program the person has just started agrees.
_user32.AllowSetForegroundWindow(-1)


def handle(window) -> int:
    """The HWND behind a GTK window."""
    return GdkWin32.Win32Surface.get_handle(window.get_surface())


def dress(window) -> None:
    """Keep GTK from drawing over a web page in its window, and the window on the screen."""
    hwnd = handle(window)
    _user32.SetWindowLongPtrW(hwnd, -16, _user32.GetWindowLongPtrW(hwnd, -16) | _CLIP_CHILDREN)
    monitor = window.get_display().get_monitor_at_surface(window.get_surface())
    free = GdkWin32.Win32Monitor.get_workarea(monitor)
    width, height = window.get_default_size()
    # GTK finds a place for all of it, but forgets its shadow: 25 pixels on each side.
    window.set_default_size(min(width, free.width - 50), min(height, free.height - 50))


def come_forward(window) -> None:
    """GTK opens and focuses a window, but may leave it behind the one in use."""
    _user32.SetForegroundWindow(wintypes.HWND(handle(window)))


# ── notifications ────────────────────────────────────────────────────────
#
# GLib shows them too, but there a click on one does nothing. Windows has them
# come from an icon beside the clock, which stays for as long as there is one.


class _Icon(ctypes.Structure):
    """NOTIFYICONDATAW"""

    _fields_ = [
        ("size", wintypes.DWORD), ("window", wintypes.HWND), ("number", wintypes.UINT),
        ("flags", wintypes.UINT), ("message", wintypes.UINT), ("picture", wintypes.HICON),
        ("tip", wintypes.WCHAR * 128), ("state", wintypes.DWORD), ("state_mask", wintypes.DWORD),
        ("body", wintypes.WCHAR * 256), ("version", wintypes.UINT), ("title", wintypes.WCHAR * 64),
        ("title_flags", wintypes.DWORD), ("guid", wintypes.DWORD * 4), ("title_picture", wintypes.HICON),
    ]


_WindowProc = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.LoadIconW.argtypes = (wintypes.HMODULE, ctypes.c_void_p)
_user32.LoadIconW.restype = wintypes.HICON
_shell32 = ctypes.WinDLL("shell32")
_shell32.Shell_NotifyIconW.argtypes = (wintypes.DWORD, ctypes.POINTER(_Icon))
_ADD, _CHANGE, _REMOVE, _USE_VERSION = 0, 1, 2, 4
_FROM_ICON = 0x8001
_CLICKED = {0x400, 0x401, 0x405}  # the icon with the mouse, with the keyboard, and the notification

_icon: _Icon | None = None
_shown: tuple[str, object] | None = None


@_WindowProc
def _icon_window(window, message, wide, long):
    if message == _FROM_ICON and long & 0xFFFF in _CLICKED and _shown is not None:
        GLib.idle_add(lambda opens: opens() and False, _shown[1])
    return _user32.DefWindowProcW(window, message, wide, long)


def _new_icon() -> _Icon:
    window = _user32.CreateWindowExW(0, "Static", None, 0, 0, 0, 0, 0, None, None, None, None)
    _user32.SetWindowLongPtrW(window, -4, ctypes.cast(_icon_window, ctypes.c_void_p).value)
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    picture = _user32.LoadIconW(kernel32.GetModuleHandleW(None), 1) or _user32.LoadIconW(None, 32512)
    atexit.register(lambda: _shown and withdraw_notification(_shown[0]))
    return _Icon(ctypes.sizeof(_Icon), window, 1, message=_FROM_ICON, picture=picture, tip="Helios", version=4)


def _fit(text: str, length: int) -> str:
    """Windows counts most emoji as two."""
    return text.encode("utf-16-le", "replace")[:length * 2].decode("utf-16-le", "ignore")


def show_notification(nid: str, title: str, body: str, opens) -> None:
    global _icon, _shown
    _icon = _icon or _new_icon()
    _icon.title, _icon.body, _icon.flags = _fit(title, 63), _fit(body, 255), 0x10
    if not _shell32.Shell_NotifyIconW(_CHANGE, _icon):  # it is not there, or Windows' own bar began anew
        _icon.flags = 0x87
        _shell32.Shell_NotifyIconW(_ADD, _icon)
        _shell32.Shell_NotifyIconW(_USE_VERSION, _icon)
        _icon.flags = 0x10
        _shell32.Shell_NotifyIconW(_CHANGE, _icon)
    _shown = nid, opens


def withdraw_notification(nid: str) -> None:
    global _shown
    if _shown is not None and _shown[0] == nid:
        _shown = None
        _shell32.Shell_NotifyIconW(_REMOVE, _icon)


# ── a second start ───────────────────────────────────────────────────────

def join_bus(app) -> None:
    """Look for a Helios that is already open, as run() does, but not for ever.

    All GTK programs of a person share one message bus here, a small program. When
    the one that started it has another home folder, GLib waits for ever: its client
    finds no secret to answer with, and says nothing. Without the bus Helios opens
    all the same, only a second start then opens a second window.
    """
    limit = Gio.Cancellable()
    timer = threading.Timer(5, limit.cancel)
    timer.start()
    try:
        app.register(limit)
    except GLib.Error:
        pass  # stopped halfway: run() asks again
    finally:
        timer.cancel()


# ── agents ───────────────────────────────────────────────────────────────

def share_console() -> None:
    """Give agents and their tools one hidden console.

    An app without a console makes Windows open a console window for every
    command-line program it starts. The console here belongs to a helper that is
    already gone; Helios keeps it, and what Helios starts inherits it.
    """
    kernel32 = ctypes.WinDLL("kernel32")
    if kernel32.GetConsoleCP():
        return  # started from a terminal
    helper = subprocess.Popen(
        [os.environ.get("COMSPEC", "cmd.exe"), "/k", "echo ready"], env=dict(os.environ),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        helper.stdout.read(1)  # it has its console now
        kernel32.AttachConsole(helper.pid)
    finally:
        helper.kill()
        helper.communicate()
