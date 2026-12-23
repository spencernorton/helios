"""How each desktop differs. Everything not named here is the same on all of them.

GTK-free, so the backend may use it.
"""

from __future__ import annotations

import os
import shlex
import subprocess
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


def adopt_login_path() -> None:
    """Give agents the PATH their owner has in a terminal.

    An app opened from the Finder starts with the system's folders only, so it
    would find neither Homebrew's tools nor an agent CLI installed with npm.
    """
    if not MAC or "SHLVL" in os.environ:
        return  # not a Mac, or started from a shell
    mark = "helios-path:"
    shell = os.environ.get("SHELL") or "/bin/zsh"
    try:
        said = subprocess.run(
            [shell, "-lic", f'printf "\\n{mark}%s\\n" "$PATH"'], env=dict(os.environ), text=True,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=5, start_new_session=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        said = ""
    found = next((line[len(mark):] for line in said.splitlines() if line.startswith(mark)), "")
    usual = ["/opt/homebrew/bin", "/usr/local/bin", os.path.expanduser("~/.local/bin")]
    folders = (found or os.environ.get("PATH", "")).split(":") + usual
    os.environ["PATH"] = ":".join(dict.fromkeys(filter(None, folders)))


# Commands for a terminal window, as text: shell on Linux and the Mac, lines of a
# .cmd file on Windows.

PAUSE = "pause" if WINDOWS else "echo; read -rp 'Press Enter to close…'"


def command_line(*argv: str) -> str:
    # Without "call", a CLI that npm installed (itself a .cmd) ends the file.
    return "call " + subprocess.list2cmdline(argv) if WINDOWS else shlex.join(argv)


def in_turn(*commands: str) -> str:
    return ("\n" if WINDOWS else "; ").join(commands)


def on_network(path: str) -> bool:
    """Whether even looking at this path could leave the computer.

    Windows signs in to the other computer as soon as a program asks about
    ``//server/share/file``. A path that an agent or a page wrote must not do
    that by itself, so Helios does not look at one.
    """
    return WINDOWS and path.replace("\\", "/").startswith("//")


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
