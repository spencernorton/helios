"""Native session identity, live external ownership and stale evidence."""

import os
import time

import pytest

from activity_fixture import VERSIONS, backend, eventually, histories
from helios.backend import execution_activity as activity
from helios.backend.session_state import discover_active_session_ids, status_for
from helios.backend.work_coordinator import WorkCoordinator
from helios.backend.work_store import ExecutionAdmissionError, WorkStoreError


def test_four_resumed_chats_and_both_other_providers(tmp_path):
    ids = {p: f"fixture-{p}" for p in VERSIONS}
    sessions = histories(tmp_path, ids)

    def statuses():
        active = discover_active_session_ids(session_ids=ids.values())
        return [status_for(s, active).state for s in sessions]

    assert statuses()[:4] == ["idle", "awaiting_response", "awaiting_response", "awaiting_response"]
    with backend(ids) as send:
        eventually(lambda: statuses() == ["working"] * 6)
        observer = WorkCoordinator()
        assert observer.reclaim_orphaned_execution_attempts() == []
        attempts = {a.provider: a for a in observer.store.list_active_execution_attempts()}
        assert len(attempts) == 6
        a = attempts["openai"]
        assert observer.store.owned_elsewhere(a.attempt_id)
        with pytest.raises(WorkStoreError, match="Another Helios"):
            observer.store.reconcile_operator_aborted_attempt(a.attempt_id)
        with pytest.raises(ExecutionAdmissionError):
            observer.start_execution_attempt(
                work_id=a.work_id,
                participant_id=a.participant_id,
                participant_generation=a.participant_generation,
                provider=a.provider,
            )
        send("anthropic", "completed")
        send("openai", "failed")
        send("google", "crash")
        send("kimi", "pid")
        send("muse", "generation")
        send("openrouter", "crash")
        eventually(lambda: statuses() == ["idle", "errored"] + ["awaiting_response"] * 4)
        assert observer.store.get_execution_attempt(a.attempt_id).usage == {"input_tokens": 3}
        # A later unanswered input must supersede a historical failure.
        path = sessions[1].path
        os.utime(path, (time.time() + 1, time.time() + 1))
        assert statuses()[1] == "awaiting_response"
        assert observer.reclaim_orphaned_execution_attempts() == []
    assert len(observer.reclaim_orphaned_execution_attempts()) == 4
    observer.store.close()


def test_crashed_owner_abandoned_turn_and_mismatched_session(tmp_path):
    ids = dict(anthropic="owner", google="abandoned", kimi="mismatch")
    sessions = histories(tmp_path, ids)
    with backend(ids) as send:
        eventually(lambda: set(ids.values()) <= discover_active_session_ids())
        sessions[2].path.write_text(
            '{"type":"user","sessionId":"mismatch","version":"helios-muse",'
            '"message":{"content":"unanswered"}}\n'
        )
        assert status_for(sessions[2], discover_active_session_ids()).state == "awaiting_response"
        send("google", "abandon")
        eventually(lambda: ids["google"] not in discover_active_session_ids())
    assert not set(ids.values()) & discover_active_session_ids()
    coord = WorkCoordinator()
    assert len(coord.store.list_active_execution_attempts()) == 3
    assert len(coord.reclaim_orphaned_execution_attempts()) == 3
    coord.store.close()


def test_reservation_and_dispatch_alone_never_count_as_activity(tmp_path):
    coord = WorkCoordinator()
    native = "reservation"
    (session,) = histories(tmp_path, {"openai": native})
    work = coord.resolve_native_work("openai", native)
    p = coord.participant(work.work_id, "openai")
    attempt = coord.start_execution_attempt(
        work_id=work.work_id,
        participant_id=p.participant_id,
        participant_generation=p.generation,
        provider=p.provider,
    )
    assert native not in discover_active_session_ids()
    coord.record_execution_dispatch(
        attempt.attempt_id, wire_prompt_text="fixture", provider_request_key="r"
    )
    coord.record_execution_acceptance(
        attempt.attempt_id, accepted_turn_id="t", provider_request_key="r"
    )
    assert status_for(session, discover_active_session_ids()).state == "awaiting_response"
    coord.store.close()


def test_old_and_malformed_reports_are_ignored(tmp_path):
    path = activity._report_path(os.getpid())
    path.parent.mkdir(exist_ok=True)
    for data in ('[0, {"abandoned":true}]', '[1e100, {"future":true}]', "incomplete", "[]"):
        path.write_text(data)
        assert not activity._read_report(os.getpid())


def test_owner_birth_boot_native_id_and_registered_child_must_match(tmp_path, monkeypatch):
    ids = {"anthropic": "fixture-owner"}
    histories(tmp_path, ids)
    with backend(ids):
        eventually(lambda: "fixture-owner" in discover_active_session_ids())
        active = discover_active_session_ids()
        view = active.views[("anthropic", "fixture-owner")]
        registry = activity.child_registry
        real = registry.read_process_identity
        from dataclasses import replace

        with monkeypatch.context() as patch:
            patch.setattr(registry, "current_boot_id", lambda: "older-boot")
            assert "fixture-owner" not in discover_active_session_ids()
        with monkeypatch.context() as patch:

            def reused(pid):
                ident = real(pid)
                return (
                    replace(ident, start_ticks=ident.start_ticks + 1) if pid == view.pid else ident
                )

            patch.setattr(registry, "read_process_identity", reused)
            assert "fixture-owner" not in discover_active_session_ids()
        with monkeypatch.context() as patch:
            patch.setattr(registry, "registered_transports", lambda: set())
            assert "fixture-owner" not in discover_active_session_ids()
        report = activity._read_report(view.pid)
        report[view.attempt_id]["binding"][-1] = "another-chat"
        monkeypatch.setattr(activity, "_read_report", lambda pid: report)
        assert "fixture-owner" not in discover_active_session_ids()
