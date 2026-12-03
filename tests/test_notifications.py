"""Regression tests for desktop notification lifecycle & dock badge hygiene."""

from __future__ import annotations

from pathlib import Path

from helios.backend import notifications, ui_state


def test_ledger_records_and_withdraws_per_session_and_mission(tmp_path: Path) -> None:
    store = ui_state.UiStateStore(tmp_path / "ui-state.json")
    ledger = notifications.NotificationLedger(store)
    withdrawn: list[str] = []

    ledger.record(notifications.finish_id("s1"), kind=notifications.KIND_FINISH, target="s1")
    ledger.record(notifications.question_id("s1"), kind=notifications.KIND_QUESTION, target="s1")
    ledger.record(notifications.finish_id("s2"), kind=notifications.KIND_FINISH, target="s2")
    ledger.record(notifications.mission_gate_id("m1"), kind=notifications.KIND_MISSION_GATE, target="m1")

    assert set(ledger.active_ids()) == {
        "helios-finish-s1",
        "helios-question-s1",
        "helios-finish-s2",
        "helios-mission-gate-m1",
    }

    # Viewing session s1 withdraws its finish notification, leaving pending question intact.
    ledger.withdraw_for_session(withdrawn.append, "s1", include_question=False)
    assert withdrawn == ["helios-finish-s1"]
    assert "helios-finish-s1" not in ledger.active_ids()
    assert "helios-question-s1" in ledger.active_ids()

    # Deleting/archiving s1 clears the pending question too.
    withdrawn.clear()
    ledger.withdraw_for_session(withdrawn.append, "s1", include_question=True)
    assert set(withdrawn) == {"helios-finish-s1", "helios-question-s1"}
    assert ledger.active_ids(target="s1") == []

    # Resolving a mission gate withdraws its notification.
    withdrawn.clear()
    ledger.withdraw_for_mission(withdrawn.append, "m1")
    assert withdrawn == ["helios-mission-gate-m1"]
    assert ledger.active_ids(kinds=(notifications.KIND_MISSION_GATE,)) == []

    # Fresh ledger instance (simulating restart) still sees s2 and withdraws all on startup.
    reloaded = notifications.NotificationLedger(ui_state.UiStateStore(tmp_path / "ui-state.json"))
    withdrawn.clear()
    reloaded.withdraw_all(withdrawn.append)
    assert withdrawn == ["helios-finish-s2"]
    assert reloaded.active_ids() == []


def test_legacy_sweep_runs_once_and_clears_untracked_ids(tmp_path: Path) -> None:
    store = ui_state.UiStateStore(tmp_path / "ui-state.json")
    ledger = notifications.NotificationLedger(store)
    withdrawn: list[str] = []

    swept = ledger.sweep_legacy_once(
        withdrawn.append,
        session_ids=["alpha", "beta"],
        mission_slugs=["ship-1"],
    )
    assert set(swept) == {
        "helios-finish-alpha",
        "helios-question-alpha",
        "helios-review-alpha",
        "helios-finish-beta",
        "helios-question-beta",
        "helios-review-beta",
        "helios-mission-gate-ship-1",
    }
    assert withdrawn == swept
    assert store.get(notifications.LEGACY_SWEEP_SETTING) is True

    # Second launch does not repeat the legacy sweep.
    withdrawn.clear()
    assert ledger.sweep_legacy_once(withdrawn.append, session_ids=["alpha"]) == []
    assert withdrawn == []
