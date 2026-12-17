"""Execution lane recovery, stuck-turn reconciliation, budget clearing, and
bounded Google slot capacity retry, split out of main_window.

Behaviour-preserving mixin: every method runs on the composed MainWindow
instance so driver-manager, WorkCoordinator, and UI state resolve identically
while isolating recovery workflows into one auditable module.
"""

from __future__ import annotations

import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib  # noqa: E402

from pathlib import Path

from helios.backend import attempt_reconciler, model_catalog
from helios.backend.process import child_registry
from helios.backend.project_perms import canonical_cwd
from helios.log import get_logger
from helios.widgets.activity_indicator import STATE_THINKING

_log = get_logger("window")


class WindowRecoveryMixin:
    """Orphan lane cleanup, operator stuck-turn recovery, budget clearing, and slot retries."""

    _CAPACITY_RETRY_TIMEOUT_SECONDS = 6.0
    _CAPACITY_RETRY_POLL_MS = 200

    def _resolve_child_registry_path(self) -> Path | None:
        registry_path = getattr(self, "_child_registry_path", None)
        if registry_path is not None:
            return Path(registry_path)
        coordinator = getattr(self, "_work_coordinator", None)
        if coordinator is not None:
            store_path = getattr(getattr(coordinator, "store", None), "path", None)
            if isinstance(store_path, Path):
                state_root = (
                    store_path.parent.parent
                    if store_path.parent.name == "work"
                    else store_path.parent
                )
                return state_root / "live-children.json"
        return None

    def _run_orphan_child_cleanup(self) -> bool:
        """Attempt orphan child cleanup and record/clear the global admission block."""
        registry_path = WindowRecoveryMixin._resolve_child_registry_path(self)
        if registry_path is None:
            self._orphan_cleanup_block_reason = ""
            return True
        try:
            outcome = child_registry.reap_orphaned_children(
                registry_path=registry_path
            )
        except Exception as exc:
            _log.warning(
                "could not reap orphaned child processes; keeping orphaned "
                "execution lanes blocked: %s",
                exc,
            )
            self._orphan_cleanup_block_reason = (
                "Helios could not confirm that previous agent processes stopped "
                f"({exc}). New agent runs remain blocked until cleanup succeeds."
            )
            return False
        for entry in outcome.reaped:
            _log.warning(
                "reaped orphaned %s child process (pid=%s, pgid=%s) "
                "from dead Helios (pid=%s)",
                entry.get("provider") or "agent",
                entry.get("pid"),
                entry.get("pgid"),
                entry.get("owner_pid"),
            )
        if not outcome.ok:
            _log.warning(
                "orphan child cleanup incomplete (remaining=%d, "
                "unresolved=%d, error=%s); keeping orphaned execution "
                "lanes blocked",
                len(outcome.remaining),
                len(outcome.unresolved),
                outcome.error or "none",
            )
            detail_parts: list[str] = []
            if outcome.remaining:
                detail_parts.append(f"{len(outcome.remaining)} surviving")
            if outcome.unresolved:
                detail_parts.append(f"{len(outcome.unresolved)} unresolved")
            if outcome.error:
                detail_parts.append(outcome.error)
            detail = ", ".join(detail_parts) or "incomplete cleanup"
            self._orphan_cleanup_block_reason = (
                "Helios could not confirm that previous agent processes stopped "
                f"({detail}). New agent runs remain blocked until cleanup succeeds."
            )
            return False
        self._orphan_cleanup_block_reason = ""
        return True

    def _ensure_orphan_cleanup_cleared(self) -> bool:
        """Retry failed orphan or launch-abort cleanup; return True only when clear."""
        aborts_clear = True
        if child_registry.has_uncleaned_aborts():
            aborts_clear = child_registry.retry_uncleaned_aborts()
            if not aborts_clear:
                self._orphan_cleanup_block_reason = (
                    child_registry.incomplete_cleanup_reason()
                )
                return False
        if not getattr(self, "_orphan_cleanup_block_reason", ""):
            return aborts_clear
        return WindowRecoveryMixin._run_orphan_child_cleanup(self)

    def _reclaim_orphaned_execution_lanes(self) -> None:
        """Reap surviving children and free lanes left by a dead Helios.

        Startup only, and it must stay that way: a Helios killed mid-turn can
        leave both live child process groups and 'running' attempt rows behind.
        Reap verified dead-owner child groups first so resuming a chat cannot
        start a duplicate agent concurrently in the same workspace, then
        release any orphaned running attempts. If orphan cleanup fails or stays
        unresolved, keep lanes blocked globally until a retry succeeds.
        """

        if not WindowRecoveryMixin._run_orphan_child_cleanup(self):
            return
        coordinator = getattr(self, "_work_coordinator", None)
        if coordinator is None:
            return
        try:
            orphans = coordinator.reclaim_orphaned_execution_attempts()
        except Exception as exc:
            _log.warning("could not reclaim orphaned execution attempts: %s", exc)
            return
        for orphan in orphans:
            _log.warning(
                "released execution attempt %s orphaned by a previous Helios",
                orphan.attempt_id,
            )

    def _on_clear_budget_block(self) -> None:
        """Reopen the selected Work after the budget breaker closed it.

        The breaker stays one-way for a process respawn; a human choice is the
        renewal path. Without this, one trip abandoned the conversation — which
        is what a notional dollar figure did on 2026-08-05.
        """
        from helios.main_window import MainWindow

        if self._destroyed:
            return
        work_id = str(self._current_work_id() or "")
        if not work_id:
            self._toast("Select a Work first — there is nothing to clear.")
            return

        blocked = getattr(self, "_budget_blocked_work_ids", None)
        latched = isinstance(blocked, set) and work_id in blocked
        coordinator = getattr(self, "_work_coordinator", None)
        cleared = False
        if coordinator is not None:
            try:
                work = coordinator.clear_budget_exhausted(
                    work_id=work_id,
                    reason="operator cleared the budget block from the menu",
                )
                cleared = getattr(work, "status", "") == "active"
            except Exception as exc:
                _log.warning("could not clear Work budget block: %s", exc)
                self._toast(f"Could not clear the budget block: {exc}")
                return

        # The in-memory latch closes the gate even when the store is healthy, so
        # it has to be released too or the Work stays blocked until restart.
        if latched:
            blocked.discard(work_id)

        if cleared or latched:
            self._toast("Budget block cleared. This Work can run again.")
        else:
            self._toast("This Work is not blocked by the budget breaker.")
        MainWindow._sync_execution_control(self)

    def _external_owner(self, work_id: str, attempts=None) -> str:
        """Also check at selection and submit, before the first poll can land."""
        coordinator = getattr(self, "_work_coordinator", None)
        owned = getattr(getattr(coordinator, "store", None), "owned_elsewhere", None)
        if not work_id or not callable(owned):
            return ""
        if attempts is None:
            attempts = coordinator.active_attempts_for_work(work_id)
        return next((a.attempt_id for a in attempts if owned(a.attempt_id) is True), "")

    def _show_external_turn(self, work_id: str, aid: str) -> None:
        composer = getattr(self, "_composer", None)
        show = getattr(composer, "set_external_turn", None)
        if not callable(show):
            return
        self._external_work = work_id if aid else ""
        if not aid:
            show("")
            return
        view = getattr(self, "_external_views", {}).get(work_id)
        text = (view.caption() if view and view.attempt_id == aid
                else "Another Helios process owns this turn")
        show(f"{text} · Sending is disabled here")
        self._stuck_attempt_banner.set_revealed(False)

    def _on_execution_views(self, _sidebar, views) -> None:
        if self._destroyed:
            return
        self._external_views = views
        work_id = self._current_work_id()
        view = views.get(work_id)
        if view:
            self._show_external_turn(work_id, view.attempt_id)
        elif getattr(self, "_external_work", ""):
            self._show_external_turn("", "")
            self._sync_stuck_attempt_banner()

    def _orphaned_attempts_for_work(self, work_id: str) -> list:
        """Return durable running attempts for work_id with no live running driver."""

        if not work_id:
            return []
        coordinator = getattr(self, "_work_coordinator", None)
        active_fn = getattr(coordinator, "active_attempts_for_work", None)
        if not callable(active_fn):
            return []
        try:
            attempts = list(active_fn(work_id) or ())
        except Exception as exc:
            _log.warning("could not inspect active attempts for %s: %s", work_id, exc)
            return []
        if not attempts:
            return []
        if WindowRecoveryMixin._external_owner(self, work_id, attempts):
            return []
        live_attempt_ids: set[str] = set()
        manager = getattr(self, "_driver_manager", None)
        drivers_fn = getattr(manager, "drivers_for_shutdown", None)
        if callable(drivers_fn):
            for drv in drivers_fn():
                aid = str(getattr(drv, "execution_attempt_id", "") or "")
                if aid and getattr(drv, "is_running", False):
                    live_attempt_ids.add(aid)
        return [att for att in attempts if att.attempt_id not in live_attempt_ids]

    def _sync_stuck_attempt_banner(self) -> None:
        """Reveal an in-UI unblock banner when the viewed Work has an orphaned attempt."""

        banner = getattr(self, "_stuck_attempt_banner", None)
        if banner is None or getattr(self, "_destroyed", False):
            return
        current_work = getattr(self, "_current_work_id", None)
        work_id = str(current_work() or "") if callable(current_work) else ""
        try:
            owner = WindowRecoveryMixin._external_owner(self, work_id)
        except Exception:
            _log.warning("Could not check the execution owner")
            return
        WindowRecoveryMixin._show_external_turn(self, work_id, owner)
        if owner:
            return
        orphaned = WindowRecoveryMixin._orphaned_attempts_for_work(self, work_id)
        if not orphaned:
            banner.set_revealed(False)
            return
        provider = orphaned[0].provider
        label = model_catalog.PROVIDER_LABELS.get(provider, provider or "provider")
        banner.set_title(
            f"This conversation is blocked by an unfinished {label} turn (not auto-replayed)."
        )
        banner.set_revealed(True)

    def _probe_orphaned_attempts_async(self, work_id: str) -> None:
        """Probe provider-native durable state off-thread after a driver exits.

        Settles automatically ONLY when provider-native state authoritatively
        proves a terminal outcome (never replaying prompts). Uncertain attempts
        stay blocked and reveal the in-UI reconciliation banner.
        """

        if not work_id or getattr(self, "_destroyed", False):
            return
        orphaned = WindowRecoveryMixin._orphaned_attempts_for_work(self, work_id)
        if not orphaned:
            return
        in_flight = getattr(self, "_probing_orphan_works", None)
        if not isinstance(in_flight, set):
            in_flight = set()
            self._probing_orphan_works = in_flight
        if work_id in in_flight:
            return
        in_flight.add(work_id)
        snapshot = list(orphaned)

        def _worker() -> None:
            probes: list[attempt_reconciler.AttemptProbeResult] = []
            for att in snapshot:
                try:
                    probes.append(attempt_reconciler.probe_attempt(att))
                except Exception as exc:  # noqa: BLE001
                    _log.warning(
                        "native state probe failed for %s: %s", att.attempt_id, exc
                    )
            GLib.idle_add(
                WindowRecoveryMixin._apply_orphaned_attempt_probes,
                self,
                work_id,
                probes,
            )

        threading.Thread(
            target=_worker,
            daemon=True,
            name="helios-reconcile-probe",
        ).start()

    def _apply_orphaned_attempt_probes(
        self,
        work_id: str,
        probes: list[attempt_reconciler.AttemptProbeResult],
    ) -> bool:
        """Apply confirmed provider-native probes on the GTK main loop."""
        from helios.main_window import MainWindow

        in_flight = getattr(self, "_probing_orphan_works", None)
        if isinstance(in_flight, set):
            in_flight.discard(work_id)
        if getattr(self, "_destroyed", False):
            return False
        if not WindowRecoveryMixin._ensure_orphan_cleanup_cleared(self):
            WindowRecoveryMixin._sync_stuck_attempt_banner(self)
            return False

        coordinator = getattr(self, "_work_coordinator", None)
        verify_fn = getattr(coordinator, "reconcile_provider_verified_attempt", None)
        still_orphaned = {
            att.attempt_id: att
            for att in WindowRecoveryMixin._orphaned_attempts_for_work(self, work_id)
        }
        settled_labels: list[str] = []
        if callable(verify_fn):
            for probe in probes:
                if not probe.is_confirmed or probe.attempt_id not in still_orphaned:
                    continue
                try:
                    verify_fn(probe.attempt_id, probe)
                except Exception as exc:  # noqa: BLE001
                    _log.warning(
                        "verified reconciliation skipped for %s: %s",
                        probe.attempt_id,
                        exc,
                    )
                    continue
                label = model_catalog.PROVIDER_LABELS.get(
                    probe.provider, probe.provider or "provider"
                )
                settled_labels.append(label)
                _log.info(
                    "reconciled orphaned %s attempt %s from %s (%s)",
                    probe.provider,
                    probe.attempt_id,
                    probe.source,
                    probe.provider_status,
                )

        current_work = getattr(self, "_current_work_id", None)
        viewing_work = str(current_work() or "") if callable(current_work) else ""
        if settled_labels:
            if viewing_work == work_id:
                label = settled_labels[0]
                toast = getattr(self, "_toast", None)
                if callable(toast):
                    toast(
                        f"Reconciled finished {label} turn from provider state (no replay)."
                    )
            MainWindow._sync_execution_control(self)
        else:
            WindowRecoveryMixin._sync_stuck_attempt_banner(self)
        return False

    def _reconcile_orphaned_attempts_confirmed(
        self,
        work_id: str,
        attempt_ids: list[str],
        *,
        verified_probes: dict[str, attempt_reconciler.AttemptProbeResult] | None = None,
    ) -> int:
        """Execute operator-confirmed reconciliation without replaying any prompt."""

        if not work_id or not attempt_ids:
            return 0
        if not WindowRecoveryMixin._ensure_orphan_cleanup_cleared(self):
            return 0
        coordinator = getattr(self, "_work_coordinator", None)
        reconcile_fn = getattr(coordinator, "reconcile_uncertain_attempt", None)
        verify_fn = getattr(coordinator, "reconcile_provider_verified_attempt", None)
        still_orphaned = {
            att.attempt_id
            for att in WindowRecoveryMixin._orphaned_attempts_for_work(self, work_id)
        }
        probes_by_id = verified_probes or {}
        cleared = 0
        for aid in attempt_ids:
            if aid not in still_orphaned:
                continue
            probe = probes_by_id.get(aid)
            if probe is not None and probe.is_confirmed and callable(verify_fn):
                verify_fn(aid, probe)
                cleared += 1
            elif callable(reconcile_fn):
                reconcile_fn(aid, reason="reconciled.operator_confirmed")
                cleared += 1
        return cleared

    def _present_reconcile_dialog(
        self,
        work_id: str,
        orphaned: list,
        probes: dict[str, attempt_reconciler.AttemptProbeResult],
    ) -> bool:
        """Show forensic probe findings and require explicit confirmation."""
        from helios.main_window import MainWindow

        if getattr(self, "_destroyed", False):
            return False
        still_orphaned = WindowRecoveryMixin._orphaned_attempts_for_work(self, work_id)
        if not still_orphaned:
            self._toast("No stuck turn needed clearing.")
            WindowRecoveryMixin._sync_stuck_attempt_banner(self)
            return False

        attempt_ids = [att.attempt_id for att in still_orphaned]
        first = still_orphaned[0]
        label = model_catalog.PROVIDER_LABELS.get(first.provider, first.provider or "provider")
        details = f"{label} attempt {first.attempt_id} (started {first.started_at})"
        if len(still_orphaned) > 1:
            details += f" and {len(still_orphaned) - 1} more"

        probe_lines: list[str] = []
        all_confirmed = True
        for att in still_orphaned:
            probe = probes.get(att.attempt_id)
            if probe is None or not probe.is_confirmed:
                all_confirmed = False
            if probe is not None and probe.detail:
                probe_lines.append(f"• {probe.detail}")
        forensic_block = "\n".join(probe_lines[:3])
        if forensic_block:
            forensic_block = f"\n\nProvider state check:\n{forensic_block}"

        if all_confirmed:
            heading = "Apply verified reconciliation?"
            body = (
                f"Provider-native state confirmed the outcome of {details}.{forensic_block}\n\n"
                "Applying this reconciliation closes the attempt with the verified provider "
                "status so you can send a new message. Helios will not replay the previous prompt."
            )
            action_label = "Apply reconciliation"
            appearance = Adw.ResponseAppearance.SUGGESTED
        else:
            heading = "Unblock this conversation?"
            body = (
                f"The previous {details} ended without a confirmed provider receipt."
                f"{forensic_block}\n\n"
                "Clearing it marks the unfinished attempt as aborted so you can send a new message. "
                "Helios will not automatically replay the previous prompt."
            )
            action_label = "Unblock conversation"
            appearance = Adw.ResponseAppearance.DESTRUCTIVE

        dlg = Adw.AlertDialog.new(heading, body)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("unblock", action_label)
        dlg.set_response_appearance("unblock", appearance)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def on_response(_dialog, response: str) -> None:
            if response != "unblock" or getattr(self, "_destroyed", False):
                return
            try:
                cleared = WindowRecoveryMixin._reconcile_orphaned_attempts_confirmed(
                    self,
                    work_id,
                    attempt_ids,
                    verified_probes=probes,
                )
            except Exception as exc:
                _log.warning("could not reconcile stuck turn for %s: %s", work_id, exc)
                self._toast(f"Could not clear the stuck turn: {exc}")
                return
            if cleared:
                if all_confirmed:
                    self._toast("Reconciled turn from verified provider state.")
                else:
                    self._toast("Unfinished turn cleared. You can send a new message.")
            else:
                self._toast("No stuck turn needed clearing.")
            MainWindow._sync_execution_control(self)

        dlg.connect("response", on_response)
        dlg.present(self)
        return False

    def _on_reconcile_stuck_turn(self) -> None:
        """Probe provider-native state and confirm with the user before clearing."""

        if getattr(self, "_destroyed", False):
            return
        if not WindowRecoveryMixin._ensure_orphan_cleanup_cleared(self):
            toast = getattr(self, "_toast", None)
            if callable(toast):
                toast(
                    getattr(self, "_orphan_cleanup_block_reason", "")
                    or "Previous agent processes could not be confirmed stopped."
                )
            return
        work_id = str(self._current_work_id() or "")
        if not work_id:
            self._toast("Select a conversation first — there is no stuck turn to clear.")
            return
        orphaned = WindowRecoveryMixin._orphaned_attempts_for_work(self, work_id)
        if not orphaned:
            coordinator = getattr(self, "_work_coordinator", None)
            active_fn = getattr(coordinator, "active_attempts_for_work", None)
            active = list(active_fn(work_id) or ()) if callable(active_fn) else []
            if active:
                self._toast(
                    "A provider process is still running for this turn. Stop it first before clearing."
                )
            else:
                self._toast("This conversation has no stuck provider turn.")
            WindowRecoveryMixin._sync_stuck_attempt_banner(self)
            return

        snapshot = list(orphaned)

        def _worker() -> None:
            probes: dict[str, attempt_reconciler.AttemptProbeResult] = {}
            for att in snapshot:
                try:
                    probes[att.attempt_id] = attempt_reconciler.probe_attempt(att)
                except Exception as exc:  # noqa: BLE001
                    _log.warning("probe failed for %s: %s", att.attempt_id, exc)
            GLib.idle_add(
                WindowRecoveryMixin._present_reconcile_dialog,
                self,
                work_id,
                snapshot,
                probes,
            )

        threading.Thread(
            target=_worker,
            daemon=True,
            name="helios-reconcile-dialog-probe",
        ).start()

    def _stage_capacity_retry_send(self, text: str) -> None:
        """Retry a Gemini send automatically once an evicted idle slot closes."""

        WindowRecoveryMixin._cancel_capacity_retry_send(self, restore_draft=False)
        target = getattr(self, "_next_chat", None)
        cwd = (
            canonical_cwd(target.project.cwd)
            if target is not None and target.project is not None
            else ""
        )
        pending = {
            "text": text,
            "work_id": str(getattr(target, "work_id", "") or "") if target is not None else "",
            "resume_id": str(getattr(target, "resume_id", "") or "") if target is not None else "",
            "cwd": cwd,
            "provider": model_catalog.PROVIDER_GOOGLE,
            "model": str(getattr(self, "_model", "") or ""),
            "deadline": time.monotonic() + WindowRecoveryMixin._CAPACITY_RETRY_TIMEOUT_SECONDS,
            "timer_id": 0,
        }
        self._pending_capacity_send = pending
        composer = getattr(self, "_composer", None)
        if composer is not None:
            composer.set_busy(True)
        toolbar = getattr(self, "_chat_toolbar", None)
        if toolbar is not None:
            toolbar.set_busy(True)
        activity = getattr(self, "_activity", None)
        if activity is not None:
            activity.set_activity(STATE_THINKING)
        pending["timer_id"] = GLib.timeout_add(
            WindowRecoveryMixin._CAPACITY_RETRY_POLL_MS,
            lambda: WindowRecoveryMixin._maybe_retry_capacity_send(self, from_timer=True),
        )

    def _cancel_capacity_retry_send(self, *, restore_draft: bool = True) -> None:
        pending = getattr(self, "_pending_capacity_send", None)
        if not isinstance(pending, dict):
            return
        self._pending_capacity_send = None
        timer_id = int(pending.get("timer_id", 0) or 0)
        if timer_id:
            try:
                GLib.source_remove(timer_id)
            except Exception as exc:
                _log.debug("capacity retry timer already cleared: %s", exc)
        if getattr(self, "_destroyed", False):
            return
        clear_busy = getattr(self, "_clear_busy_ui", None)
        if callable(clear_busy) and getattr(self, "_driver", None) is None:
            clear_busy()
        text = str(pending.get("text", "") or "")
        if restore_draft and text:
            GLib.idle_add(self._restore_blocked_execution_send, text)

    def _maybe_retry_capacity_send(self, *, from_timer: bool = False) -> bool:
        from helios.main_window import MainWindow

        pending = getattr(self, "_pending_capacity_send", None)
        if not isinstance(pending, dict) or getattr(self, "_destroyed", False):
            return False
        target = getattr(self, "_next_chat", None)
        cwd = (
            canonical_cwd(target.project.cwd)
            if target is not None and target.project is not None
            else ""
        )
        matches_target = (
            target is not None
            and str(getattr(target, "work_id", "") or "") == pending["work_id"]
            and str(getattr(target, "resume_id", "") or "") == pending["resume_id"]
            and cwd == pending["cwd"]
            and self._selected_provider() == pending["provider"]
            and str(getattr(self, "_model", "") or "") == pending["model"]
        )
        if not matches_target:
            WindowRecoveryMixin._cancel_capacity_retry_send(self, restore_draft=True)
            return False
        manager = getattr(self, "_driver_manager", None)
        capacity = (
            manager.prepare_provider_start(
                pending["provider"], MainWindow._MAX_LIVE_GOOGLE_DRIVERS
            )
            if manager is not None
            else "busy"
        )
        if capacity == "ready":
            text = pending["text"]
            WindowRecoveryMixin._cancel_capacity_retry_send(self, restore_draft=False)
            MainWindow._on_composer_send(self, getattr(self, "_composer", None), text)
            return False
        if capacity == "busy" or time.monotonic() >= pending["deadline"]:
            WindowRecoveryMixin._cancel_capacity_retry_send(self, restore_draft=True)
            self._toast(
                "Gemini session slots are still busy — your draft is kept."
                if capacity == "busy"
                else "An idle Gemini session took too long to close — your draft is kept."
            )
            return False
        return from_timer
