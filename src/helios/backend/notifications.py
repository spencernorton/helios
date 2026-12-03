"""Persistent tracking for desktop notifications so dock badges never stick.

GNOME Shell's MessageTray keeps `org.gtk.Notifications` entries across window
focus changes and application restarts until the user clears each card or the
app withdraws it by ID. Any notification ID sent without a matching withdrawal
inflates the desktop icon badge count indefinitely.

Pure stdlib + `ui_state` (no `gi` imports) so the backend test lane exercises
the full lifecycle deterministically.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from helios.backend import ui_state

ACTIVE_NOTIFICATIONS_KEY = "active_notifications"
LEGACY_SWEEP_SETTING = "notification_legacy_sweep_v1"

KIND_FINISH = "finish"
KIND_QUESTION = "question"
KIND_MISSION_GATE = "mission_gate"


def finish_id(session_id: str) -> str:
    return f"helios-finish-{session_id}"


def question_id(session_id: str) -> str:
    return f"helios-question-{session_id}"


def mission_gate_id(slug: str) -> str:
    return f"helios-mission-gate-{slug}"


def _read_entries(store: ui_state.UiStateStore) -> dict[str, dict[str, str]]:
    raw = store.get(ACTIVE_NOTIFICATIONS_KEY, {})
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, dict[str, str]] = {}
    for notif_id, meta in raw.items():
        if not isinstance(notif_id, str) or not notif_id:
            continue
        if isinstance(meta, dict):
            kind = str(meta.get("kind") or "")
            target = str(meta.get("target") or "")
        else:
            kind, target = "", ""
        cleaned[notif_id] = {"kind": kind, "target": target}
    return cleaned


def _write_entries(
    store: ui_state.UiStateStore,
    entries: dict[str, dict[str, str]],
) -> None:
    store.set(ACTIVE_NOTIFICATIONS_KEY, entries)


class NotificationLedger:
    """Tracks outstanding desktop notification IDs in `ui_state`."""

    def __init__(self, store: ui_state.UiStateStore | None = None) -> None:
        self._store = store

    def _state(self) -> ui_state.UiStateStore:
        return self._store if self._store is not None else ui_state.store()

    def record(self, notif_id: str, *, kind: str, target: str) -> None:
        if not notif_id:
            return
        store = self._state()
        entries = _read_entries(store)
        entries[notif_id] = {"kind": kind, "target": target}
        _write_entries(store, entries)

    def forget(self, *notif_ids: str) -> list[str]:
        removed: list[str] = []
        ids = [nid for nid in notif_ids if nid]
        if not ids:
            return removed
        store = self._state()
        entries = _read_entries(store)
        for nid in ids:
            if entries.pop(nid, None) is not None:
                removed.append(nid)
        if removed:
            _write_entries(store, entries)
        return removed

    def active_ids(
        self,
        *,
        kinds: Iterable[str] | None = None,
        target: str | None = None,
    ) -> list[str]:
        kind_set = set(kinds) if kinds is not None else None
        entries = _read_entries(self._state())
        result: list[str] = []
        for nid, meta in entries.items():
            if kind_set is not None and meta.get("kind") not in kind_set:
                continue
            if target is not None and meta.get("target") != target:
                continue
            result.append(nid)
        return result

    def withdraw(
        self,
        withdraw_fn: Callable[[str], Any],
        notif_ids: Iterable[str],
    ) -> list[str]:
        """Withdraw each ID via `withdraw_fn` and remove it from the ledger."""
        seen: list[str] = []
        unique: list[str] = []
        for nid in notif_ids:
            if nid and nid not in seen:
                seen.append(nid)
                unique.append(nid)
        if not unique:
            return []
        for nid in unique:
            try:
                withdraw_fn(nid)
            except Exception:
                pass
        self.forget(*unique)
        return unique

    def withdraw_for_session(
        self,
        withdraw_fn: Callable[[str], Any],
        session_id: str,
        *,
        include_question: bool = False,
    ) -> list[str]:
        """Withdraw notifications belonging to `session_id`."""
        if not session_id:
            return []
        kinds = (KIND_FINISH, KIND_QUESTION) if include_question else (KIND_FINISH,)
        ids = self.active_ids(kinds=kinds, target=session_id)
        # Always include canonical finish ID (and question ID if requested) so
        # untracked notifications from before tracking are withdrawn too.
        ids.append(finish_id(session_id))
        if include_question:
            ids.append(question_id(session_id))
        return self.withdraw(withdraw_fn, ids)

    def withdraw_for_mission(
        self,
        withdraw_fn: Callable[[str], Any],
        slug: str,
    ) -> list[str]:
        if not slug:
            return []
        ids = self.active_ids(kinds=(KIND_MISSION_GATE,), target=slug)
        ids.append(mission_gate_id(slug))
        return self.withdraw(withdraw_fn, ids)

    def withdraw_all(
        self,
        withdraw_fn: Callable[[str], Any],
        *,
        kinds: Iterable[str] | None = None,
    ) -> list[str]:
        return self.withdraw(withdraw_fn, self.active_ids(kinds=kinds))

    def sweep_legacy_once(
        self,
        withdraw_fn: Callable[[str], Any],
        *,
        session_ids: Iterable[str],
        mission_slugs: Iterable[str] = (),
    ) -> list[str]:
        """One-time cleanup of untracked notifications left by earlier releases.

        Earlier Helios releases sent `helios-finish-<sid>` and
        `helios-mission-gate-<slug>` without ever withdrawing them, leaving
        stale cards in the desktop notification tray that inflated dock badges.
        Withdrawing an unknown ID is a silent no-op on org.gtk.Notifications.
        """
        store = self._state()
        if store.get(LEGACY_SWEEP_SETTING, False):
            return []
        ids: list[str] = []
        for sid in session_ids:
            if sid:
                ids.append(finish_id(sid))
                ids.append(question_id(sid))
                ids.append(f"helios-review-{sid}")
        for slug in mission_slugs:
            if slug:
                ids.append(mission_gate_id(slug))
        withdrawn = self.withdraw(withdraw_fn, ids)
        store.set(LEGACY_SWEEP_SETTING, True)
        return withdrawn
