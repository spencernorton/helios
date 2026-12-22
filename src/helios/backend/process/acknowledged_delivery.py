"""Shared behavior for drivers that wait for a native delivery acknowledgment."""

import io
import json
from typing import Any

from gi.repository import GLib

from helios.backend.process.message_queue import (
    ExecutionTerminalEvidence, MessageDelivery, UserMessageQueueMixin,
)
from helios.backend.sensitive_text import scrub_sensitive


def _lines(stream):
    # The subprocess uses bufsize=0 so stdin never retries a buffered write
    # on close. Buffer the read side only: FileIO.readline reads byte by byte.
    return io.BufferedReader(stream) if isinstance(stream, io.RawIOBase) else stream


class AcknowledgedDeliveryMixin(UserMessageQueueMixin):
    """Shared process state and line transport for Gemini, Muse and Kimi."""

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def is_busy(self) -> bool:
        return self._is_busy

    @property
    def is_initializing(self) -> bool:
        return (
            self.is_running and not self._session_id
            and not self._stopped and not self._accounting_failed
        )

    @property
    def is_accepting_input(self) -> bool:
        return (
            self._accepting_input
            and not self._stopped
            and not self._accounting_failed
            and self.is_running
        )

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def cwd(self) -> str:
        return self._cwd

    @property
    def model(self) -> str:
        return self._model

    @property
    def permission_mode(self) -> str:
        return self._permission_mode

    @property
    def live_session_id(self) -> str:
        return self._session_id

    @property
    def last_activity(self) -> float:
        return self._last_activity

    @property
    def effort_key(self) -> str:
        return self._effort

    def _flush_user_queue(self) -> None:
        """Keep a written queue head provisional until native acceptance."""
        if not self._user_queue or self.queue_held or not self.is_accepting_input \
                or self._uncertain_queue_delivery is not None:
            return
        reason = self._execution_block_reason()
        if reason:
            self.emit("error", reason)
            return
        delivery = self._user_queue[0]
        self._queue_dispatch_in_progress = True
        try:
            outcome = self.send_user_text(delivery[1])
        finally:
            self._queue_dispatch_in_progress = False
        if outcome.accepted or outcome.uncertain:
            self._uncertain_queue_delivery = delivery
        elif not self._is_busy:
            # The window keeps the queue while a dispatch is under way, so the
            # refusal itself could not return it.
            self.emit("error", "The queued message was not sent. It is back in the composer.")

    def _refuse(self, message: str, *, reserved: bool) -> MessageDelivery:
        """Say why a message was not sent.

        A prompt that waited for startup already has a reservation. Free it
        first: the window acts on the error at once, and a reservation left
        behind would make the chat refuse every later message.
        """
        if reserved and not self._release_unsent_attempt():
            self._hold_accounting_failure(
                "Helios could not close the unsent reservation. This Work remains blocked.")
        else:
            self.emit("error", message)
        return MessageDelivery("rejected")

    def _finish_predispatch_attempt(self) -> bool:
        if self._startup_pending_text is None:
            return True
        self._startup_pending_text = None
        self._is_busy = False
        return self._release_unsent_attempt()

    def _release_unsent_attempt(self) -> bool:
        return self._finish_execution_with_evidence(
            ExecutionTerminalEvidence(
                evidence_type="local_abort", status="aborted",
                reason_code="local_abort", queue_disposition="restored"))

    def _write(self, message: dict) -> bool:
        if not self._proc or not self._proc.stdin:
            return False
        line = (json.dumps(message) + "\n").encode()
        try:
            offset = 0
            while offset < len(line):
                written = self._proc.stdin.write(line[offset:])
                if not isinstance(written, int) or written <= 0:
                    raise OSError("incomplete input write")
                offset += written
            self._proc.stdin.flush()
        except (OSError, ValueError):
            return False
        return True

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        for line in _lines(proc.stderr):
            detail, _ = scrub_sensitive(line.decode("utf-8", errors="replace"))
            self._stderr = (self._stderr + detail)[-4000:]

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for raw_line in _lines(proc.stdout):
            try:
                message = json.loads(raw_line)
            except (ValueError, RecursionError):
                continue
            GLib.idle_add(self._dispatch_message, message)
        code = proc.wait()
        GLib.idle_add(self._on_exit, code)


class JsonRpcDeliveryMixin(AcknowledgedDeliveryMixin):
    """Muse and Kimi correlate replies by request ID. Notifications have no ID."""

    def _send(self, method: str, params: dict | None = None, *, notify: bool = False) -> bool:
        if not self._proc or not self._proc.stdin:
            return False
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if not notify:
            self._rpc_seq += 1
            message["id"] = self._rpc_seq
            self._pending_rpc[self._rpc_seq] = method
        return self._write(message)

    def _respond(self, request_id: Any, result: Any) -> bool:
        return self._write({"jsonrpc": "2.0", "id": request_id, "result": result})

    def end_input(self) -> None:
        self._accepting_input = False
        self._finish_predispatch_attempt()
        if self._proc is not None and self._proc.stdin is not None:
            try:
                self._proc.stdin.close()
            except OSError:
                pass
