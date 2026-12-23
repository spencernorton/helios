"""What macOS and Windows say about a running process.

On Linux ``child_registry`` reads ``/proc`` itself and nothing here is used
(``NATIVE`` is False). Only facts live here. Every rule about which process may
be signalled stays in ``child_registry``, one copy for all systems.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from pathlib import Path

NATIVE = sys.platform in ("darwin", "win32")

# state, parent, group, session, start, owner: ProcessIdentity after its pid.
# ``start`` never changes while a process lives and is higher in newer ones.
Facts = tuple[str, int, int, int, int, int]


if sys.platform == "darwin":
    import ctypes
    import struct

    _libc = ctypes.CDLL(None, use_errno=True)
    _libc.proc_pidinfo.argtypes = (
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_void_p,
        ctypes.c_int,
    )
    # <sys/proc_info.h>: flavor number, struct layout.
    _BSDINFO = 3, struct.Struct("=12I16s32s6I2Q")
    # The same plus a serial number for this process and for the one that
    # started it. Not in the public header, so _BSDINFO stays as the fallback.
    _WITH_SERIAL = 18, struct.Struct("=12I16s32s6I2Q16s2Q24x")
    # No start time, but it answers for other users' processes.
    _SHORTINFO = 13, struct.Struct("=4I16s8I")
    _STATES = {4: "T", 5: "Z"}  # SSTOP and SZOMB, <sys/proc.h>
    _KERN_PROCARGS2 = (1, 49)
    # ``start`` is the start second and the serial number in one 64-bit value.
    # Counting from 2020 keeps it inside SQLite's signed integers until 2088.
    _EPOCH = 1_600_000_000
    _LOW = 0xFFFF_FFFF

    def _query(pid: int, flavor: tuple[int, struct.Struct]) -> tuple | None:
        number, layout = flavor
        buf = ctypes.create_string_buffer(layout.size)
        # 1: also answer for a finished process nobody has collected yet.
        size = _libc.proc_pidinfo(pid, number, 1, buf, layout.size)
        return layout.unpack(buf.raw) if size == layout.size else None

    def _sysctl(name: bytes, size: int) -> bytes:
        room = ctypes.c_size_t(size)
        buf = ctypes.create_string_buffer(size)
        failed = _libc.sysctlbyname(name, buf, ctypes.byref(room), None, 0)
        return b"" if failed else buf.raw[: room.value]

    def _lineage(pid: int) -> tuple[tuple, int, int] | None:
        """BSD info, start, and the serial of the process that started it (or 0)."""
        info = _query(pid, _WITH_SERIAL)
        serial, parent = info[23:25] if info else (0, 0)
        info = info or _query(pid, _BSDINFO)
        if info is None:
            return None
        second, micro = info[20:22]
        return info, max(0, second - _EPOCH) << 32 | (serial or micro) & _LOW, parent & _LOW

    def boot_id() -> str | None:
        return _sysctl(b"kern.bootsessionuuid", 64).rstrip(b"\0").decode("ascii", "replace") or None

    def identity(pid: int) -> Facts | None:
        found = _lineage(pid)
        if found is None:
            other = _query(pid, _SHORTINFO)
            if other is None:
                return None
            return _STATES.get(other[3], "S"), other[1], other[2], other[2], 0, other[6]
        info, start, _parent = found
        group = info[15]
        try:
            session = os.getsid(pid)
        except OSError:  # finished
            session = group
        return _STATES.get(info[1], "S"), info[4], group, session, start, info[5]

    def pids() -> list[int] | None:
        room = _libc.proc_listallpids(None, 0) + 256
        buf = (ctypes.c_int * room)()
        count = _libc.proc_listallpids(buf, ctypes.sizeof(buf))
        return list(buf[:count]) if count > 0 else None

    def _arguments(pid: int) -> tuple[list[bytes], list[bytes]]:
        """argv and environment. No environment for Apple's own programs."""
        mib = (ctypes.c_int * 3)(*_KERN_PROCARGS2, pid)
        size = ctypes.c_size_t(0)
        if _libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0):
            return [], []
        size.value += 4096
        buf = ctypes.create_string_buffer(size.value)
        if _libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0):
            return [], []
        count = int.from_bytes(buf.raw[:4], sys.byteorder)
        _program, _, rest = buf.raw[4 : size.value].partition(b"\0")
        parts = rest.lstrip(b"\0").split(b"\0")
        return parts[:count], parts[count:]

    def argv(pid: int) -> list[str]:
        return [arg.decode("utf-8", "replace") for arg in _arguments(pid)[0]]

    def has_env(pid: int, entry: str) -> bool | None:
        """None: this process does not show its environment."""
        environment = _arguments(pid)[1]
        return entry.encode() in environment if any(environment) else None

    def program(pid: int) -> Path | None:
        buf = ctypes.create_string_buffer(4096)
        if _libc.proc_pidpath(pid, buf, len(buf)) <= 0:
            return None
        return Path(os.fsdecode(buf.value))

    def exists(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
        return True

    def group_pids(group: int) -> list[int] | None:
        every = pids()
        if every is None:
            return None
        return [pid for pid in every if (facts := identity(pid)) and facts[2] == group]

    def descendants(roots: Iterable[tuple[int, int]]) -> set[int]:
        """Everything ``roots`` (pid, start) started, including through a process
        that has exited since.

        The result gets signalled, so a wrong root must never match. The system's
        first processes have the lowest serials and started everything else.
        """
        booted = int.from_bytes(_sysctl(b"kern.boottime", 16)[:8], sys.byteorder) - _EPOCH
        family = {start & _LOW: start for _pid, start in roots if start >> 32 >= booted > 0}
        links = {pid: seen[1:] for pid in pids() or () if (seen := _lineage(pid))}
        found: set[int] = set()
        while more := {
            pid
            for pid, (start, parent) in links.items()
            if parent and pid not in found and start > family.get(parent, start)
        }:
            found |= more
            family |= {links[pid][0] & _LOW: links[pid][0] for pid in more}
        # Nothing Helios started can have started Helios.
        return set() if os.getpid() in found else found


elif sys.platform == "win32":
    import psutil

    _ME = psutil.Process().username()

    def _start(pid: int) -> int | None:
        try:
            return round(psutil.Process(pid).create_time() * 1_000_000)
        except (psutil.Error, OSError):
            return None

    def boot_id() -> str | None:
        # Windows records a start as a date, so pid and start already differ
        # across restarts and nothing about the boot is needed.
        return "windows"

    def identity(pid: int) -> Facts | None:
        start = _start(pid)
        if start is None:
            return None
        try:
            proc = psutil.Process(pid)
            mine = proc.username() == _ME
            parent = proc.ppid()
        except psutil.AccessDenied:
            mine, parent = False, 0
        except (psutil.Error, OSError):
            return None
        return "S", parent, pid, pid, start, os.getuid() if mine else -1

    def pids() -> list[int] | None:
        return psutil.pids()

    def argv(pid: int) -> list[str]:
        try:
            return psutil.Process(pid).cmdline()
        except (psutil.Error, OSError):
            return []

    def has_env(pid: int, entry: str) -> bool | None:
        name, _, value = entry.partition("=")
        try:
            return psutil.Process(pid).environ().get(name) == value
        except (psutil.Error, OSError):
            return None

    def program(pid: int) -> Path | None:
        try:
            return Path(psutil.Process(pid).exe())
        except (psutil.Error, OSError):
            return None

    def exists(pid: int) -> bool:
        return psutil.pid_exists(pid)

    def group_pids(group: int) -> list[int] | None:
        """Windows has no process groups: a group is a process and its descendants."""
        start = _start(group)
        leader = {group} if start is not None else set()
        return sorted(leader | descendants({(group, start or 0)}))

    def descendants(roots: Iterable[tuple[int, int]]) -> set[int]:
        """Everything ``roots`` (pid, start) started. Windows keeps the number of
        a parent that has exited, and may reuse it: a real child is never older."""
        tree = psutil._psplatform.ppid_map()  # one snapshot for all of them
        family, found = dict(roots), set()
        while more := {pid for pid, parent in tree.items() if parent in family} - found - {0}:
            for pid in more:
                start = _start(pid)
                if start is None or start < family[tree[pid]]:
                    del tree[pid]
                else:
                    found.add(pid)
                    family.setdefault(pid, start)
        return found
