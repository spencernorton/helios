"""A CLI reporting the id it resolved an alias to is not a model switch.

Switching a Claude chat from Sonnet to ``opus[1m]`` opened a leg for
``opus[1m]``; when Claude Code then started on that model it reported
``claude-opus-5-5``, the string differed, and a third leg opened. The session
list then said "3 models" and the transcript showed a second switch divider.
"""

from __future__ import annotations

import json

import pytest

from helios.backend.model_identity import reported_model_matches
from helios.backend.work_coordinator import WorkCoordinator
from helios.backend.work_store import WorkStore


@pytest.mark.parametrize(
    ("recorded", "reported"),
    [
        ("opus[1m]", "claude-opus-5-5"),
        ("opus", "claude-opus-5-5"),
        ("sonnet[1m]", "claude-sonnet-5-5[1m]"),
        ("claude-opus-5-5", "opus[1m]"),
        ("anthropic:opus[1m]", "claude-opus-5-5"),
        ("haiku", "claude-haiku-4-5-20251001"),
        ("claude-opus-5-5", "claude-opus-5-5[1m]"),
        ("opus", "opus[1m]"),
        ("", "claude-opus-5-5"),
        ("opus[1m]", ""),
        ("gpt-6.2-sol", "gpt-6.2-sol"),
    ],
)
def test_same_model_spellings_match(recorded, reported):
    assert reported_model_matches(recorded, reported)


@pytest.mark.parametrize(
    ("recorded", "reported"),
    [
        ("opus[1m]", "claude-sonnet-5-5"),
        ("sonnet[1m]", "opus[1m]"),
        ("claude-opus-4-8", "claude-opus-5-5"),
        ("gpt-6.2-astra", "gpt-6.2-sol"),
        ("opus", "gpt-6.2-sol"),
        ("fable[1m]", "claude-opus-5-5"),
    ],
)
def test_different_models_do_not_match(recorded, reported):
    assert not reported_model_matches(recorded, reported)


TWINS = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5"}


def _twins() -> dict[str, str]:
    return dict(TWINS)


@pytest.fixture
def store(tmp_path):
    value = WorkStore(tmp_path / "state" / "work" / "work.db")
    try:
        yield value
    finally:
        value.close()


def _claude_work(store: WorkStore) -> str:
    work = store.create_work(cwd="/repo", lead_provider="anthropic")
    store.enable_continuity(work.work_id)
    store.bind_participant(work.work_id, "anthropic", native_session_id="sid-1")
    store.ensure_initial_work_leg(
        work.work_id,
        provider="anthropic",
        model="sonnet[1m]",
        native_session_id="sid-1",
        transcript_path="/t/sid-1.jsonl",
    )
    return work.work_id


def _models(store: WorkStore, work_id: str) -> list[str]:
    return [leg.model for leg in store.list_work_legs(work_id)]


def test_session_report_after_a_switch_keeps_one_leg_per_model(store):
    work_id = _claude_work(store)
    coordinator = WorkCoordinator(store)
    # The user's switch, recorded by the model picker with the alias.
    store.append_work_leg(
        work_id,
        provider="anthropic",
        model="opus[1m]",
        native_session_id="sid-1",
        started_turn_index=68,
    )
    # Claude Code restarts on the new model and reports what it resolved.
    coordinator.bind_work_leg_session(
        work_id,
        provider="anthropic",
        model="claude-opus-5-5",
        native_session_id="sid-1",
        transcript_path="/t/sid-1.jsonl",
    )
    assert _models(store, work_id) == ["sonnet[1m]", "opus[1m]"]


def test_session_report_of_another_family_still_opens_a_leg(store):
    work_id = _claude_work(store)
    WorkCoordinator(store).bind_work_leg_session(
        work_id,
        provider="anthropic",
        model="claude-opus-5-5",
        native_session_id="sid-1",
    )
    assert _models(store, work_id) == ["sonnet[1m]", "claude-opus-5-5"]


def test_explicit_switch_from_alias_to_an_older_pin_is_still_a_switch(store):
    work_id = _claude_work(store)
    store.append_work_leg(
        work_id,
        provider="anthropic",
        model="claude-sonnet-4-6",
        native_session_id="sid-1",
        started_turn_index=12,
    )
    assert _models(store, work_id) == ["sonnet[1m]", "claude-sonnet-4-6"]


def test_reopening_the_store_folds_legs_saved_by_the_old_bug(tmp_path):
    path = tmp_path / "state" / "work" / "work.db"
    store = WorkStore(path, claude_twins=_twins)
    try:
        work_id = _claude_work(store)
        store.bind_participant(work_id, "openai", native_thread_id="gpt-1")
        # What earlier versions saved for sonnet -> opus -> GPT -> back to
        # Claude: the reported id opened leg 3, and leg 4 handed off from it.
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="opus[1m]",
            native_session_id="sid-1",
            started_turn_index=68,
        )
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="claude-opus-5-5",
            native_session_id="sid-1",
        )
        store.append_work_leg(
            work_id,
            provider="openai",
            model="gpt-6.2-sol",
            native_session_id="gpt-1",
            handoff_from_leg_seq=3,
        )
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="opus[1m]",
            native_session_id="sid-1",
            started_turn_index=90,
        )
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="claude-opus-5-5",
            native_session_id="sid-1",
        )
        assert len(store.list_work_legs(work_id)) == 6
    finally:
        store.close()

    reopened = WorkStore(path, claude_twins=_twins)
    try:
        legs = reopened.list_work_legs(work_id)
        # Folded legs keep the pinned model the chat runs on today.
        assert [(leg.leg_seq, leg.model) for leg in legs] == [
            (1, "sonnet[1m]"),
            (2, "claude-opus-5-5"),
            (3, "gpt-6.2-sol"),
            (4, "claude-opus-5-5"),
        ]
        assert [leg.handoff_from_leg_seq for leg in legs] == [None, 1, 2, 3]
    finally:
        reopened.close()

    # Nothing left to fold: a second open changes nothing.
    again = WorkStore(path, claude_twins=_twins)
    try:
        assert [leg.model for leg in again.list_work_legs(work_id)] == [
            "sonnet[1m]",
            "claude-opus-5-5",
            "gpt-6.2-sol",
            "claude-opus-5-5",
        ]
    finally:
        again.close()


def test_repair_keeps_a_real_same_session_switch_with_turns(tmp_path):
    path = tmp_path / "state" / "work" / "work.db"
    store = WorkStore(path, claude_twins=_twins)
    try:
        work_id = _claude_work(store)
        # A pinned leg followed by a real switch to the alias at turn 53.
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="claude-sonnet-5-5",
            native_session_id="sid-1",
            started_turn_index=20,
        )
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="opus[1m]",
            native_session_id="sid-1",
            started_turn_index=53,
        )
    finally:
        store.close()
    reopened = WorkStore(path, claude_twins=_twins)
    try:
        assert _models(reopened, work_id) == [
            "sonnet[1m]",
            "claude-sonnet-5-5",
            "opus[1m]",
        ]
    finally:
        reopened.close()


@pytest.mark.parametrize(
    "manifest",
    [
        {
            "schema": 1,
            "mode": "same_session",
            "from_model": "opus[1m]",
            "to_model": "claude-opus-4-8",
        },
        # The resumed-session fallback writes a preview manifest with no
        # marker, and a later capsule commit replaces a marked one.
        {"schema": 1, "to_model": "claude-opus-4-8", "through_seq": 4},
        None,
    ],
)
def test_repair_keeps_an_explicit_switch_whose_transcript_was_unreadable(tmp_path, manifest):
    # An explicit switch records turn index 0 when the transcript could not
    # be read. A pin other than the alias's own twin is a different model,
    # so it is kept whatever its manifest says.
    path = tmp_path / "state" / "work" / "work.db"
    store = WorkStore(path, claude_twins=_twins)
    try:
        work_id = _claude_work(store)
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="opus[1m]",
            native_session_id="sid-1",
            started_turn_index=30,
        )
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="claude-opus-4-8",
            native_session_id="sid-1",
            started_turn_index=0,
            capsule_manifest=manifest,
        )
    finally:
        store.close()
    reopened = WorkStore(path, claude_twins=_twins)
    try:
        assert _models(reopened, work_id) == [
            "sonnet[1m]",
            "opus[1m]",
            "claude-opus-4-8",
        ]
    finally:
        reopened.close()


def test_repair_keeps_a_pinned_leg_followed_by_its_alias(tmp_path):
    # The CLI reports pinned ids, never aliases, so pinned -> alias is a
    # user's choice even at turn 0.
    path = tmp_path / "state" / "work" / "work.db"
    store = WorkStore(path, claude_twins=_twins)
    try:
        work_id = _claude_work(store)
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="claude-opus-5-5",
            native_session_id="sid-1",
            started_turn_index=9,
        )
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="opus[1m]",
            native_session_id="sid-1",
        )
    finally:
        store.close()
    reopened = WorkStore(path, claude_twins=_twins)
    try:
        assert _models(reopened, work_id) == [
            "sonnet[1m]",
            "claude-opus-5-5",
            "opus[1m]",
        ]
    finally:
        reopened.close()


def test_repair_remaps_a_pending_capsule_that_hands_off_from_a_folded_leg(tmp_path):
    path = tmp_path / "state" / "work" / "work.db"
    store = WorkStore(path, claude_twins=_twins)
    try:
        work_id = _claude_work(store)
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="opus[1m]",
            native_session_id="sid-1",
            started_turn_index=68,
        )
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="claude-opus-5-5",
            native_session_id="sid-1",
        )
        gpt = store.bind_participant(work_id, "openai", native_thread_id="gpt-1")
        attempt = store.start_execution_attempt(
            work_id,
            gpt.participant_id,
            provider="openai",
            expected_participant_generation=gpt.generation,
        )
        store.record_execution_dispatch(
            attempt.attempt_id,
            wire_prompt_text="handoff prompt",
            provider_request_key="req-1",
            pending_capsule={"through_seq": 0, "handoff_from_leg_seq": 3},
        )
    finally:
        store.close()
    reopened = WorkStore(path, claude_twins=_twins)
    try:
        row = reopened._conn.execute(
            "SELECT pending_capsule_json FROM execution_attempts WHERE attempt_id = ?",
            (attempt.attempt_id,),
        ).fetchone()
        assert json.loads(row[0])["handoff_from_leg_seq"] == 2
        assert _models(reopened, work_id) == ["sonnet[1m]", "claude-opus-5-5"]
    finally:
        reopened.close()


def _seed_phantom(path) -> str:
    store = WorkStore(path, claude_twins=_twins)
    try:
        work_id = _claude_work(store)
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="opus[1m]",
            native_session_id="sid-1",
            started_turn_index=68,
        )
        store.append_work_leg(
            work_id,
            provider="anthropic",
            model="claude-opus-5-5",
            native_session_id="sid-1",
        )
        return work_id
    finally:
        store.close()


@pytest.mark.parametrize("twins", [None, {}, {"opus": "claude-opus-6"}])
def test_repair_does_nothing_without_a_trusted_twin(tmp_path, twins):
    path = tmp_path / "state" / "work" / "work.db"
    work_id = _seed_phantom(path)
    reopened = WorkStore(path, claude_twins=lambda: twins)
    try:
        assert _models(reopened, work_id) == ["sonnet[1m]", "opus[1m]", "claude-opus-5-5"]
    finally:
        reopened.close()


def test_repair_survives_a_failing_twin_lookup(tmp_path):
    path = tmp_path / "state" / "work" / "work.db"
    work_id = _seed_phantom(path)

    def broken() -> dict[str, str]:
        raise OSError("cache unreadable")

    reopened = WorkStore(path, claude_twins=broken)
    try:
        assert len(reopened.list_work_legs(work_id)) == 3
    finally:
        reopened.close()


def test_current_claude_twins_reads_the_discovery_cache(monkeypatch):
    from helios.backend import model_catalog

    rows = [
        ["opus[1m]", "Opus 5.5", "Latest", ""],
        ["haiku", "Haiku 5.5", "Latest", ""],
        ["claude-opus-5-5", "Opus 5.5", "Opus", ""],
        ["claude-opus-4-8", "Opus 4.8", "Opus", ""],
        ["claude-haiku-5-5-20261001", "Haiku 5.5 (2026-10-01)", "Haiku", ""],
    ]
    cache = {
        "entries": rows,
        "anthropic_policy_rev": model_catalog._ANTHROPIC_POLICY_REV,
    }
    monkeypatch.setattr(model_catalog, "_read_json", lambda _path: cache)
    monkeypatch.setattr(model_catalog, "claude_binary_changed", lambda: False)
    assert model_catalog.current_claude_twins() == {
        "opus": "claude-opus-5-5",
        "haiku": "claude-haiku-5-5-20261001",
    }
    # A CLI newer than the cache, or no cache at all, gives no mapping.
    monkeypatch.setattr(model_catalog, "claude_binary_changed", lambda: True)
    assert model_catalog.current_claude_twins() is None
    monkeypatch.setattr(model_catalog, "_read_json", lambda _path: {})
    assert model_catalog.current_claude_twins() is None


def test_folding_an_explicit_pin_to_the_alias_twin_keeps_the_chat_pinned(tmp_path):
    # An explicit switch from opus[1m] to its twin claude-opus-5-5 whose
    # marker was lost looks like a CLI report. Folding it must not put the
    # floating alias back: a reopened chat resumes on the tail leg's model,
    # and the alias would move to the next Opus when one ships.
    path = tmp_path / "state" / "work" / "work.db"
    work_id = _seed_phantom(path)
    reopened = WorkStore(path, claude_twins=_twins)
    try:
        legs = reopened.list_work_legs(work_id)
        assert [leg.model for leg in legs] == ["sonnet[1m]", "claude-opus-5-5"]
        assert legs[-1].started_turn_index == 68
        assert legs[-1].transcript_path == ""
    finally:
        reopened.close()
    # A later alias advance changes nothing for this chat.
    later = WorkStore(path, claude_twins=lambda: {"opus": "claude-opus-6"})
    try:
        assert later.list_work_legs(work_id)[-1].model == "claude-opus-5-5"
    finally:
        later.close()


def test_current_claude_twins_refuses_a_cached_fallback_list(monkeypatch):
    # A scan that found nothing (a launcher wrapper, say) caches the built-in
    # fallback list, which names older models than the CLI resolves to.
    from helios.backend import model_catalog

    fallback_rows = [
        [e.id, e.label, e.group, e.description] for e in model_catalog.FALLBACK_ANTHROPIC
    ]
    cache = {
        "entries": fallback_rows,
        "anthropic_policy_rev": model_catalog._ANTHROPIC_POLICY_REV,
    }
    monkeypatch.setattr(model_catalog, "_read_json", lambda _path: cache)
    monkeypatch.setattr(model_catalog, "claude_binary_changed", lambda: False)
    assert model_catalog.current_claude_twins() is None
    cache["entries"] = [["opus[1m]", "Opus 5.5"], "junk"]
    assert model_catalog.current_claude_twins() is None
