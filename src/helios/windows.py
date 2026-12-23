"""The Windows window and the hidden console. Loaded only on Windows."""

from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes

import gi

# Before any window exists: PyGObject keeps the first class it makes for a type,
# and without this the one for a window would lack what is asked for below.
gi.require_version("GdkWin32", "4.0")
from gi.repository import GdkWin32  # noqa: E402

#: The system's text: family, and its size in pixels.
TEXT = ("Segoe UI Variable Text", 14)
#: helios.css has the rest of the look under this name.
STYLE = "helios-windows"

_user32 = ctypes.WinDLL("user32")
_user32.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)
_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.SetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
_CLIP_CHILDREN = 0x02000000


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
