"""How each desktop differs. Everything not named here is the same on all of them.

GTK-free, so the backend may use it.
"""

from __future__ import annotations

import os
import sys

MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"

#: Ubuntu's icon theme draws this name as a globe. Elsewhere Helios brings its own.
GLOBE_ICON = "globe-symbolic" if MAC or WINDOWS else "network-workgroup-symbolic"

_MAC_KEYS = {"Ctrl": "⌘", "Shift": "⇧", "Enter": "↩"}


def keys(shortcut: str) -> str:
    """A shortcut as this desktop writes it: "Ctrl+Shift+P" is "⇧⌘P" on a Mac."""
    if not MAC:
        return shortcut
    *held, key = shortcut.split("+")
    return "".join(_MAC_KEYS[name] for name in reversed(held)) + _MAC_KEYS.get(key, key)


def accel(accelerator: str) -> str:
    """GTK reads <Primary> as Control everywhere, but a Mac uses Command."""
    return accelerator.replace("<Primary>", "<Meta>") if MAC else accelerator


def opened_path(fd: int) -> str:
    """Where the file behind an open descriptor really is."""
    if MAC:
        import fcntl

        return os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).rstrip(b"\0"))
    if WINDOWS:
        import ctypes
        import msvcrt

        buffer = ctypes.create_unicode_buffer(32768)
        name = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
        name.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32)
        if not name(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value.removeprefix("\\\\?\\")
    return os.readlink(f"/proc/self/fd/{fd}")
