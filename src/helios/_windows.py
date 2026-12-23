"""What Python lacks on Windows, so Helios keeps one copy of its file and process code.

``helios/__init__`` loads this before anything else, and only on Windows. A
process group is a Job Object there (see ``backend/process/host.py``).
"""

from __future__ import annotations

import builtins
import ctypes
import errno
import io
import msvcrt
import os
import select
import signal
import subprocess
import sys
import time
import types

from helios import desktop
from helios.backend.process import host

# Windows ends a program, without a word, that asks C for an unknown date format or
# for a file number that is closed. Elsewhere that is an error, and here too with
# something to call instead: any function that changes nothing.
ctypes.cdll.ucrtbase._set_invalid_parameter_handler(
    ctypes.cast(ctypes.windll.kernel32.GetCurrentProcessId, ctypes.c_void_p))

# ── Files ───────────────────────────────────────────────────────────────

# Otherwise os.read() on a file from os.open() changes line endings.
ctypes.cdll.ucrtbase._set_fmode(os.O_BINARY)
os.O_CLOEXEC = os.O_NONBLOCK = 0
os.O_DIRECTORY = 0  # Windows does not open a folder by its path at all
os.O_NOFOLLOW = 1 << 30  # not a flag of Windows: read below
_os_open, _io_open, _replace = os.open, io.open, os.replace


def _open_fd(path, flags: int, mode: int = 0o777, *, dir_fd=None) -> int:
    # Known gap: a link put in place between this check and the open is followed.
    if flags & os.O_NOFOLLOW and os.path.islink(path):
        raise OSError(errno.ELOOP, "Is a symbolic link", path)
    return _os_open(path, flags & ~os.O_NOFOLLOW, mode)


def _open(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None, closefd=True, opener=None):
    """Text keeps its line endings, so an agent's edit does not touch every line of a file."""
    if newline is None and "b" not in mode and any(way in mode for way in "wax"):
        newline = "\n"
    return _io_open(file, mode, buffering, encoding, errors, newline, closefd, opener)


def _replace_when_free(source, target, **kwargs) -> None:
    """Windows refuses while anyone has the file open, which a reader does for a moment."""
    for pause in (0.01, 0.03, 0.1, 0.3):
        try:
            return _replace(source, target, **kwargs)
        except PermissionError:
            time.sleep(pause)
    return _replace(source, target, **kwargs)


os.open, os.replace = _open_fd, _replace_when_free
io.open = builtins.open = _open


# ── Processes ───────────────────────────────────────────────────────────

signal.SIGKILL, signal.SIGCONT = 9, 18
_kill = os.kill


def _kill_or_ask(pid: int, sig: int) -> None:
    # As Windows reads it, signal 0 is Ctrl+C: a question would end the program.
    if not host.exists(pid):
        raise ProcessLookupError(errno.ESRCH, "No such process")
    if sig not in (0, signal.SIGCONT):
        _kill(pid, sig)


def _killpg(group: int, sig: int) -> None:
    if not host.group_pids(group):
        raise ProcessLookupError(errno.ESRCH, "No such process group")
    if sig not in (0, signal.SIGCONT):
        host.end_group(group)


def _group_of(pid: int) -> int:
    facts = host.identity(pid)
    if facts is None:
        raise ProcessLookupError(errno.ESRCH, "No such process")
    return facts[2]


os.kill, os.killpg = _kill_or_ask, _killpg
os.getpgid = os.getsid = _group_of
os.getpgrp = lambda: 0
os.getuid = os.geteuid = lambda: 0  # as os.stat() reports every file's owner


class _Popen(subprocess.Popen):
    def __init__(self, args, *more, start_new_session: bool = False, **kwargs) -> None:
        if not isinstance(args, str | os.PathLike):
            args = desktop.direct([os.fsdecode(arg) for arg in args])
        super().__init__(args, *more, **kwargs)
        if isinstance(self.stdin, io.TextIOWrapper):
            self.stdin.reconfigure(newline="\n")
        if start_new_session:
            host.adopt(self.pid)

    def terminate(self) -> None:
        # npm installs a program as a .cmd file, so the program itself is a child.
        if self.pid in host.group_pids(self.pid):
            host.end_group(self.pid)
        else:
            super().terminate()

    kill = terminate


subprocess.Popen = _Popen


def _execve(_program, argv, env) -> None:
    """Windows would end this program and start the other as a stranger to whoever
    waits for this one. So this one stays, and ends with it."""
    child = subprocess.Popen(argv, env=env, stdin=0, stdout=1, stderr=2, start_new_session=True)
    host.tie(child.pid)
    os._exit(ctypes.c_int(child.wait()).value)


os.execve = _execve


# ── Waiting on a pipe ───────────────────────────────────────────────────

_kernel32 = ctypes.WinDLL("kernel32")
_select_sockets = select.select
# Known gap: a write to a program that stopped reading waits for it.
os.set_blocking = lambda _fd, _blocking: None


def _has_data(handle: int) -> bool:
    waiting = ctypes.c_ulong()
    ok = _kernel32.PeekNamedPipe(ctypes.c_void_p(handle), None, 0, None, ctypes.byref(waiting), None)
    return not ok or waiting.value > 0  # a closed pipe is readable: it says so


def _select(readers, writers, errors, timeout=None):
    """Windows can wait on sockets. Helios waits on its agents' pipes."""
    try:
        pipes = [(it, msvcrt.get_osfhandle(it if isinstance(it, int) else it.fileno())) for it in readers]
        for it in writers:
            msvcrt.get_osfhandle(it if isinstance(it, int) else it.fileno())
    except (OSError, ValueError):
        return _select_sockets(readers, writers, errors, timeout)
    end = None if timeout is None else time.monotonic() + timeout
    while True:
        ready = [it for it, handle in pipes if _has_data(handle)]
        if ready or writers or (end is not None and time.monotonic() >= end):
            return ready, list(writers), []
        time.sleep(0.01)


select.select = _select


# ── File locks ──────────────────────────────────────────────────────────

fcntl = types.ModuleType("fcntl")
fcntl.LOCK_SH, fcntl.LOCK_EX, fcntl.LOCK_NB, fcntl.LOCK_UN = 1, 2, 4, 8


def _flock(fd: int, operation: int) -> None:
    how = msvcrt.LK_UNLCK if operation & 8 else msvcrt.LK_NBLCK if operation & 4 else msvcrt.LK_LOCK
    at = os.lseek(fd, 0, os.SEEK_CUR)
    os.lseek(fd, 1 << 40, os.SEEK_SET)  # far past the end: the content stays readable
    try:
        msvcrt.locking(fd, how, 1)
    finally:
        os.lseek(fd, at, os.SEEK_SET)


fcntl.flock = _flock
sys.modules["fcntl"] = fcntl
