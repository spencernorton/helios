"""What Python lacks on Windows, so Helios keeps one copy of its file and process code.

``helios/__init__`` loads this before anything else, and only on Windows. A
process group is a Job Object there (see ``backend/process/host.py``).
"""

from __future__ import annotations

import ctypes
import errno
import msvcrt
import os
import select
import signal
import subprocess
import sys
import time
import types

from helios.backend.process import host

# Otherwise os.read() on a file from os.open() changes line endings.
ctypes.cdll.ucrtbase._set_fmode(os.O_BINARY)
# Windows cannot open a folder or a pipe by its path, so only O_NOFOLLOW is
# missed: readers of files from a repository check for links themselves.
for _name in ("O_CLOEXEC", "O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"):
    if not hasattr(os, _name):
        setattr(os, _name, 0)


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
    def __init__(self, *args, start_new_session: bool = False, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if start_new_session:
            host.adopt(self.pid)


subprocess.Popen = _Popen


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
