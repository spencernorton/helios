"""Shared behavior for drivers that wait for a native delivery acknowledgment."""

import json

from gi.repository import GLib

from helios.backend.process.message_queue import ExecutionTerminalEvidence, UserMessageQueueMixin


class AcknowledgedDeliveryMixin(UserMessageQueueMixin):
    def _flush_user_queue(self) -> None:
        """Keep a written queue head provisional until native acceptance."""
        if not self._user_queue or not self.is_accepting_input \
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

    def _finish_predispatch_attempt(self) -> bool:
        if self._startup_pending_text is None:
            return True
        self._startup_pending_text = None
        self._is_busy = False
        return self._finish_execution_with_evidence(
            ExecutionTerminalEvidence(
                evidence_type="local_abort", status="aborted",
                reason_code="local_abort", queue_disposition="restored"))

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for raw_line in proc.stdout:
            try:
                message = json.loads(raw_line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            GLib.idle_add(self._dispatch_message, message)
        code = proc.wait()
        GLib.idle_add(self._on_exit, code)
