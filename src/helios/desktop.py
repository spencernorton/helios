"""How each desktop differs. Everything not named here is the same on all of them.

GTK-free, so the backend may use it.
"""

from __future__ import annotations

import errno
import os
import re
import shlex
import shutil
import subprocess
import sys

MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"

#: Ubuntu's icon theme draws this name as a globe, and so does Helios's copy of it.
GLOBE_ICON = "network-workgroup-symbolic"

#: Pango's own "Sans" is an older font on a Mac and on Windows. helios.css has the font
#: for code on Windows once more.
TEXT_FONT = ".AppleSystemUIFont" if MAC else "Segoe UI Variable Text" if WINDOWS else "Sans"
CODE_FONT = "Cascadia Mono,Consolas" if WINDOWS else "monospace"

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


def short_path(path: str) -> str:
    """The last two names of a folder, as a label for it."""
    names = [name for name in re.split(r"[\\/]" if WINDOWS else "/", path) if name]
    return os.sep.join(names[-2:]) if len(names) > 1 else path or "(root)"


def adopt_login_path() -> None:
    """Give agents the PATH their owner has in a terminal.

    An app opened from the Finder starts with the system's folders only, so it
    would find neither Homebrew's tools nor an agent CLI installed with npm.
    """
    # A script's "open -a Helios" hands SHLVL on, too, but then launchd is the parent.
    if not MAC or ("SHLVL" in os.environ and os.getppid() != 1):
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


def set_file_limit() -> None:
    """Let Helios have 10,240 files open on a Mac, the number that macOS plans for.

    An app from the Dock may have 256, which several agents at once can use up. A
    shell can allow a million, and VTE then runs out of stack as it starts a shell.
    """
    if MAC:
        import resource

        most = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(10240, most), most))


# Commands for a terminal window, as text: shell on Linux and the Mac, lines of a
# .cmd file on Windows.

PAUSE = "pause" if WINDOWS else "echo; read -rp 'Press Enter to close…'"


def command_line(*argv: str) -> str:
    # Without "call", a CLI that npm installed (itself a .cmd) ends the file.
    return "call " + subprocess.list2cmdline(argv) if WINDOWS else shlex.join(argv)


def in_turn(*commands: str) -> str:
    return ("\n" if WINDOWS else "; ").join(commands)


def direct(argv: list[str]) -> list[str]:
    """The same command without a .cmd file in between.

    npm installs a program on Windows as a .cmd file. cmd.exe reads the arguments
    of one a second time: it drops all that follows a line break, and runs what
    follows an ``&`` as a command of its own. A chat's text must not get there.
    """
    shim = shutil.which(argv[0]) if WINDOWS else None
    if shim is None or not shim.lower().endswith((".cmd", ".bat")):
        return argv
    folder = os.path.join(os.path.dirname(os.path.abspath(shim)), "")
    node = folder + "node.exe"
    known = {"%_prog%": node if os.path.isfile(node) else "node", "%dp0%": folder, "%~dp0": folder}
    with open(shim, encoding="utf-8", errors="replace") as file:
        lines = [line.strip() for line in file]
    # npm's last line: … & "%_prog%"  "%dp0%/node_modules/…/cli.js" %*
    last = next((line for line in reversed(lines) if line.endswith("%*")), "")
    last = last.removesuffix("%*").rpartition("& ")[2].lstrip("@")
    last = re.sub("|".join(known), lambda name: known[name[0]], last)
    started = [quoted or bare for quoted, bare in re.findall(r'"([^"]*)"|(\S+)', last)]
    if started and "%" not in last and shutil.which(started[0]):
        return started + argv[1:]
    if re.search(r'["%&|<>^!\r\n]', "".join(argv[1:])):
        raise OSError(errno.EINVAL, "Helios cannot see which program this file starts", shim)
    return argv


def trash(path: str | os.PathLike[str]) -> None:
    """Move a file or a folder to the desktop's trash, or raise OSError and leave it."""
    from gi.repository import Gio, GLib

    try:
        Gio.File.new_for_path(os.fspath(path)).trash(None)
    except GLib.Error as exc:
        raise OSError(exc.message) from exc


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
