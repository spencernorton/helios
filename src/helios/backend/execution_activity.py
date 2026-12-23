"""Read-only projection of admitted turns, including drivers in other processes.

The reservation is durable and must survive uncertain delivery. A live owner
protects it from startup recovery, but only its matching, busy driver can
supply activity. No provider payloads, prompts or credentials enter reports.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import tempfile
import threading
import time
import weakref
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from helios.backend.process import child_registry, host
from helios.paths import state_dir

_SAMPLE_SECONDS = 1.5
_MAX_AGE = 4 * _SAMPLE_SECONDS
_MAX_REPORT = 256 * 1024
_MAX_RUNNING = 256


def record_owner(conn, attempt_id: str) -> None:
    identity = child_registry.read_process_identity(os.getpid())
    boot = child_registry.current_boot_id()
    if identity and boot:
        conn.execute(
            "INSERT INTO execution_owners VALUES (?, ?, ?, ?)",
            (attempt_id, boot, identity.pid, identity.start_ticks),
        )


def _live(pid: int, ticks: int, *, parent: int | None = None) -> bool:
    ident = child_registry.read_process_identity(pid)
    return bool(
        ident
        and ident.uid == os.getuid()
        and ident.start_ticks == ticks
        and ident.state not in ("Z", "X", "x")
        and (parent is None or ident.ppid == parent)
    )


def other_owner(conn, attempt_id: str) -> bool:
    """Recovery guard, including the interval before dispatch and quiet turns."""
    row = conn.execute(
        "SELECT boot, pid, ticks FROM execution_owners WHERE attempt_id = ?",
        (attempt_id,),
    ).fetchone()
    if not row or row[1] == os.getpid():
        return False
    boot, pid, ticks = row
    current = child_registry.current_boot_id()
    if current and current != boot:
        return False
    # Insufficient permission to inspect an existing process is not proof of death.
    ident = child_registry.read_process_identity(pid)
    if ident is None:
        return host.exists(pid) if host.NATIVE else os.path.exists(f"/proc/{pid}")
    return ident.start_ticks == ticks and ident.state not in ("Z", "X", "x")


def _report_path(pid: int) -> Path:
    return state_dir() / "work" / f"activity-{pid}.json"


def _snapshot(driver, aid: str) -> dict | None:
    if (
        not driver.is_running
        or not (driver.is_busy or getattr(driver, "has_background_work", False))
        or driver.provider != driver._helios_participant_provider
    ):
        return None
    native = driver._confirmed_execution_native_id()
    if not native:
        return None
    child = getattr(driver, "_child_identity", None)
    if driver.provider == "openai" and getattr(driver, "_hub", None):
        child = driver._hub.transport_identity
    if driver.provider == "openrouter":
        # The HTTP driver runs in a thread, with no provider subprocess. Only
        # Linux lists a thread like a process; elsewhere Helios stands for it.
        worker = getattr(driver, "_worker", None)
        if not worker or not worker.is_alive():
            return None
        child = child_registry.read_process_identity(
            os.getpid() if host.NATIVE else worker.native_id
        )
    if child is None:
        return None
    pending = any(
        getattr(driver, attr, None)
        for attr in (
            "_pending_questions",
            "_pending_tool_approvals",
            "_pending_interactions",
            "_pending_inputs",
            "_pending_approvals",
            "_pending_requests",
        )
    )
    tools = getattr(driver, "turn_tools", None)
    sample = dict(
        binding=[
            driver._helios_work_id,
            driver._helios_participant_id,
            driver._helios_participant_generation,
            driver.provider,
            native,
        ],
        child=[child.pid, child.start_ticks],
        question=pending,
        progress=driver._observed_output_at,
        tool=bool(tools and tools.current(time.monotonic())),
        stalled=getattr(driver, "_observed_stall", False),
    )
    return sample if driver.execution_attempt_id == aid else None


def _publish(path: Path, samples: dict) -> None:
    if not samples:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = json.dumps([time.monotonic(), samples], allow_nan=False).encode()
    if len(data) > _MAX_REPORT:
        return
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


_lock = threading.Lock()
_drivers: dict[str, weakref.ReferenceType] = {}
_observer = None


def _observe(path: Path) -> None:
    global _observer
    while True:
        with _lock:
            current = list(_drivers.items())
        samples = {}
        for aid, ref in current:
            driver = ref()
            if driver is None or driver.execution_attempt_id != aid:
                with _lock:
                    _drivers.pop(aid, None)
                continue
            try:
                if sample := _snapshot(driver, aid):
                    samples[aid] = sample
            except Exception:
                # A disappearing transport or an unsupported third-party
                # driver has no trustworthy observation.
                pass
            finally:
                del driver
        try:
            _publish(path, samples)
        except (OSError, ValueError):
            pass  # Existing observations expire independently.
        with _lock:
            if not _drivers:
                _observer = None
                return
        time.sleep(_SAMPLE_SECONDS)


def observe(driver, aid: str) -> None:
    """One sampler per backend. Never wait on a file or provider on the UI loop."""
    global _observer
    if not getattr(driver, "_helios_participant_id", ""):
        return
    with _lock:
        _drivers[aid] = weakref.ref(driver)
        if _observer is None or not _observer.is_alive():
            _observer = threading.Thread(
                target=_observe,
                args=(_report_path(os.getpid()),),
                name="helios-activity",
                daemon=True,
            )
            _observer.start()


@dataclass(frozen=True)
class ExecutionView:
    work_id: str
    attempt_id: str
    provider: str
    native_id: str
    started: float
    pid: int
    state: str = "reserved"
    progress: float = 0.0
    question: bool = False
    tool: bool = False
    waiting: bool = False
    finished: float = 0.0

    def caption(self, *, compact: bool = False) -> str:
        if self.state != "working":
            return "Another Helios process owns this turn. Activity is unconfirmed."
        if self.question:
            return (
                "Answer needed elsewhere"
                if compact
                else "Answer required in the other Helios process"
            )
        if self.tool:
            return "Tool running elsewhere" if compact else "Tool running in another Helios process"
        if self.waiting:
            return (
                "Waiting for progress"
                if compact
                else "Waiting for progress in another Helios process"
            )
        if self.progress:
            seconds = max(0, int(time.monotonic() - self.progress))
            age = f"{seconds}s" if seconds < 60 else f"{seconds // 60}m"
            owner = "External" if compact else "Another Helios process"
            return f"{owner} · progress {age} ago"
        return "Working elsewhere" if compact else "Working in another Helios process"


def _read_report(pid: int) -> dict:
    try:
        fd = os.open(_report_path(pid), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            others = info.st_mode & 0o077 if os.name == "posix" else 0
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or others:
                return {}
            raw = f.read(_MAX_REPORT + 1)
        if len(raw) <= _MAX_REPORT:
            stamp, data = json.loads(raw)
            if (
                isinstance(data, dict)
                and type(stamp) is float
                and 0 <= time.monotonic() - stamp <= _MAX_AGE
            ):
                return data
    except (OSError, TypeError, ValueError, RecursionError):
        pass
    return {}


def _timestamp(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


def _view(row, reports, boot, transports, quiet_seconds) -> ExecutionView | None:
    work, aid, provider = row["work_id"], row["attempt_id"], row["provider"]
    native, pid, ticks = row["native_id"], row["pid"], row["ticks"]
    participant, generation = row["participant_id"], row["participant_generation"]
    args = (work, aid, provider, native, _timestamp(row["started_at"]), pid)
    status = row["status"]
    if status != "running":
        if row["receipt"] and status in ("completed", "failed", "budgetLimited"):
            return ExecutionView(*args, state=status, finished=_timestamp(row["finished_at"]))
        return None
    if not boot or boot != row["boot"] or not _live(pid, ticks):
        return None
    reserved = ExecutionView(*args)
    if not row["dispatched"]:
        return reserved
    if pid not in reports:
        reports[pid] = _read_report(pid)
    sample = reports[pid].get(aid)
    if not isinstance(sample, dict) or sample.get("binding") != [
        work,
        participant,
        generation,
        provider,
        native,
    ]:
        return reserved
    child, birth = sample["child"]
    if provider == "openrouter":
        ours = child == pid if host.NATIVE else Path(f"/proc/{pid}/task/{child}").is_dir()
        if not _live(child, birth) or not ours:
            return reserved
    else:
        if (boot, pid, ticks, provider, child, birth) not in transports:
            return reserved
        if not _live(child, birth, parent=pid):
            return reserved
    progress = sample["progress"]
    if type(progress) is not float or not 0 <= progress <= time.monotonic():
        return reserved
    if any(type(sample[key]) is not bool for key in ("question", "stalled", "tool")):
        return reserved
    quiet = time.monotonic() - progress if progress else time.time() - reserved.started
    question, tool = sample["question"], sample["tool"]
    waiting = not (question or tool) and (sample["stalled"] or quiet >= quiet_seconds)
    return ExecutionView(*args, "working", progress, question, tool, waiting)


# One indexed lookup per binding in a single read transaction. The latest
# attempt of this Work must still be the matching generation and native leg.
_SELECT = """
    SELECT a.attempt_id, a.work_id, a.participant_id, a.participant_generation,
           a.provider, b.native_id, a.started_at, a.status, a.finished_at,
           a.terminal_receipt_json != '{}' AS receipt, a.prompt_digest != '' AS dispatched,
           o.boot, o.pid, o.ticks
    FROM execution_attempts a
    JOIN execution_owners o ON o.attempt_id = a.attempt_id
    JOIN participants p ON p.participant_id = a.participant_id
         AND p.generation = a.participant_generation AND p.provider = a.provider
         AND p.work_id = a.work_id AND p.status = 'active'
    JOIN native_bindings b ON b.participant_id = p.participant_id AND b.provider = p.provider
         AND b.generation = p.generation AND b.status = 'active'
         AND b.native_id = coalesce(nullif(p.native_thread_id,''),p.native_session_id)
         AND b.native_id = a.native_binding_id
"""


def _query_view_rows(db: sqlite3.Connection, session_ids=()) -> list[sqlite3.Row]:
    db.execute("BEGIN")
    try:
        rows = db.execute(
            _SELECT + " WHERE a.status='running' ORDER BY a.started_at DESC LIMIT ?",
            (_MAX_RUNNING,),
        ).fetchall()
        ids = tuple(session_ids)[:512]
        if ids:
            rows += db.execute(
                _SELECT
                + f"""
                WHERE b.native_id IN ({",".join("?" for _ in ids)})
                AND a.attempt_id = (SELECT attempt_id FROM execution_attempts
                    WHERE work_id = p.work_id ORDER BY started_at DESC, attempt_id DESC LIMIT 1)
                AND a.status != 'running'
            """,
                ids,
            ).fetchall()
        return rows
    finally:
        try:
            if db.in_transaction:
                db.rollback()
        except sqlite3.Error:
            pass


class ViewsReader:
    """Thread-safe persistent read-only SQLite reader for execution views.

    Reuses one ``mode=ro`` connection per database inode to avoid cold opens on
    every sidebar refresh. Each read ends its transaction immediately so WAL
    checkpoints are never held open, and inode changes or errors reopen cleanly.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._key: tuple[str, int, int] | None = None
        self._closed = False

    def _drop_conn(self) -> None:
        conn = self._conn
        self._conn = None
        self._key = None
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def read_rows(self, path: Path, session_ids=()) -> list[sqlite3.Row]:
        resolved = path.absolute()
        with self._lock:
            if self._closed:
                return []
            try:
                st = os.stat(resolved)
                key = (str(resolved), st.st_dev, st.st_ino)
                if self._conn is None or self._key != key:
                    self._drop_conn()
                    conn = sqlite3.connect(
                        resolved.as_uri() + "?mode=ro",
                        uri=True,
                        timeout=0.05,
                        check_same_thread=False,
                    )
                    conn.row_factory = sqlite3.Row
                    conn.execute("PRAGMA query_only = ON")
                    self._conn = conn
                    self._key = key
                return _query_view_rows(self._conn, session_ids)
            except (OSError, sqlite3.Error):
                self._drop_conn()
                return []

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._drop_conn()


def read_views(
    path: Path, session_ids=(), *, quiet_seconds=120, reader: ViewsReader | None = None
) -> dict[tuple[str, str], ExecutionView]:
    """Bounded background read, including active conversations hidden by a filter."""
    result = {}
    if reader is not None:
        rows = reader.read_rows(path, session_ids)
    else:
        try:
            with closing(
                sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.05)
            ) as db:
                db.row_factory = sqlite3.Row
                rows = _query_view_rows(db, session_ids)
        except sqlite3.Error:
            return result
    reports = {}
    boot = child_registry.current_boot_id()
    transports = (
        child_registry.registered_transports()
        if any(r["status"] == "running" for r in rows)
        else set()
    )
    for row in rows:
        try:
            view = _view(row, reports, boot, transports, quiet_seconds)
            if view:
                result.setdefault((view.provider, view.native_id), view)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
    return result
