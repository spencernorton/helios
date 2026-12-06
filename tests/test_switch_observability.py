"""Model switches leave a trace, and a steer's capsule is not sent twice."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from helios.backend import switch_telemetry
from helios.backend.process.message_queue import PreparedPrompt
from helios.backend.switch_telemetry import SwitchTelemetry, telemetry_key
from helios.backend.transcript import Turn
from helios.backend.work_coordinator import WorkCoordinator, tag_driver
from helios.backend.work_store import WorkStore


class _Lines:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, fmt: str, *args) -> None:
        self.lines.append(fmt % args)


@pytest.fixture
def lines(monkeypatch) -> _Lines:
    recorder = _Lines()
    monkeypatch.setattr(switch_telemetry, "_log", recorder)
    return recorder


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_a_settled_switch_logs_its_path_and_time_then_its_first_reply(lines):
    clock = _Clock()
    telemetry = SwitchTelemetry(clock)
    probe = telemetry.begin(
        path="live",
        from_provider="anthropic",
        from_model="sonnet[1m]",
        to_provider="anthropic",
        to_model="opus[1m]",
    )
    clock.now += 0.412
    telemetry.settled(probe, key="work:w1", ok=True)
    telemetry.arm(("work:w1",))
    assert lines.lines == [
        "model switch anthropic:sonnet[1m] -> anthropic:opus[1m] via live in 412 ms"
    ]

    telemetry.first_reply(
        ("work:w1",),
        {
            "usage": {
                "input_tokens": 3,
                "cache_creation_input_tokens": 75_100,
                "cache_read_input_tokens": 13_400,
                "output_tokens": 210,
            }
        },
    )
    assert lines.lines[-1] == (
        "first reply after switch to anthropic:opus[1m] (via live): input 3, "
        "cache write 75100, cache read 13400, output 210 tokens"
    )
    # Only the first reply is attributed to the switch.
    telemetry.first_reply(("work:w1",), {"usage": {"input_tokens": 9}})
    assert len(lines.lines) == 2


def test_whole_turn_usage_wins_over_the_last_request(lines):
    telemetry = SwitchTelemetry(_Clock())
    probe = telemetry.begin(
        path="fresh",
        from_provider="anthropic",
        from_model="opus[1m]",
        to_provider="openai",
        to_model="gpt-6.2-sol",
    )
    telemetry.settled(probe, key="work:w2", ok=True)
    telemetry.arm(("work:w2",))
    telemetry.first_reply(
        ("work:w2",),
        {
            "usage": {"input_tokens": 1, "cache_read_input_tokens": 1},
            "turn_usage": {"input_tokens": 7_000, "cache_read_input_tokens": 2_000, "output_tokens": 40},
        },
    )
    assert lines.lines[-1].endswith("input 7000, cache write 0, cache read 2000, output 40 tokens")


def test_an_empty_turn_usage_is_not_replaced_by_session_totals(lines):
    telemetry = SwitchTelemetry(_Clock())
    probe = telemetry.begin(
        path="resumed",
        from_provider="google",
        from_model="gemini-4-neon",
        to_provider="google",
        to_model="gemini-4-carbon",
    )
    telemetry.settled(probe, key="work:w6", ok=True)
    telemetry.arm(("work:w6",))
    telemetry.first_reply(
        ("work:w6",), {"turn_usage": {}, "usage": {"input_tokens": 480_000}}, provider="google"
    )
    assert lines.lines[-1] == (
        "first reply after switch to google:gemini-4-carbon (via resumed): no usage reported"
    )


def test_a_failed_switch_says_so_and_awaits_no_reply(lines):
    clock = _Clock()
    telemetry = SwitchTelemetry(clock)
    probe = telemetry.begin(
        path="staged",
        from_provider="google",
        from_model="gemini-4-neon",
        to_provider="google",
        to_model="gemini-4-carbon",
    )
    clock.now += 0.05
    telemetry.settled(probe, key="work:w3", ok=False, detail="binding refused", path="fresh")
    assert lines.lines == [
        "model switch google:gemini-4-neon -> google:gemini-4-carbon via fresh "
        "failed after 50 ms: binding refused"
    ]
    assert not telemetry.awaiting("work:w3")
    telemetry.first_reply(("work:w3",), {"usage": {"input_tokens": 1}})
    assert len(lines.lines) == 1


def test_a_reply_without_usage_is_still_reported(lines):
    telemetry = SwitchTelemetry(_Clock())
    probe = telemetry.begin(
        path="resumed", from_provider="kimi", from_model="a", to_provider="kimi", to_model="b"
    )
    telemetry.settled(probe, key="work:w4", ok=True)
    telemetry.arm(("work:w4",))
    telemetry.first_reply(("missing", "work:w4"), {"subtype": "success"})
    assert lines.lines[-1] == "first reply after switch to kimi:b (via resumed): no usage reported"


def test_the_old_providers_late_result_does_not_count_as_the_reply(lines):
    telemetry = SwitchTelemetry(_Clock())
    probe = telemetry.begin(
        path="fresh",
        from_provider="anthropic",
        from_model="opus[1m]",
        to_provider="openai",
        to_model="gpt-6.2-sol",
    )
    telemetry.settled(probe, key="work:w5", ok=True)
    telemetry.arm(("work:w5",))
    telemetry.first_reply(("work:w5",), {"usage": {"input_tokens": 111}}, provider="anthropic")
    assert telemetry.awaiting("work:w5")
    telemetry.first_reply(("work:w5",), {"usage": {"input_tokens": 999}}, provider="openai")
    assert lines.lines[-1].startswith("first reply after switch to openai:gpt-6.2-sol")
    assert "input 999" in lines.lines[-1]


def test_the_turn_running_before_the_next_send_is_not_the_reply(lines):
    # Gemini emits ``error`` before the old turn's ``result``; the error
    # handler can complete a queued Google-to-Google switch in between.
    telemetry = SwitchTelemetry(_Clock())
    probe = telemetry.begin(
        path="fresh",
        from_provider="google",
        from_model="gemini-4-neon",
        to_provider="google",
        to_model="gemini-4-carbon",
    )
    telemetry.settled(probe, key="work:w7", ok=True)
    telemetry.first_reply(("work:w7",), {"usage": {"input_tokens": 111}}, provider="google")
    assert telemetry.awaiting("work:w7")
    telemetry.arm(("work:w7",))
    telemetry.first_reply(("work:w7",), {"usage": {"input_tokens": 999}}, provider="google")
    assert "input 999" in lines.lines[-1]
    assert not telemetry.awaiting("work:w7")


def test_a_send_admitted_before_the_live_switch_settles_is_the_reply(lines):
    # Claude's set_model answers asynchronously; the next send can be
    # admitted first.
    telemetry = SwitchTelemetry(_Clock())
    probe = telemetry.begin(
        path="live",
        from_provider="anthropic",
        from_model="sonnet[1m]",
        to_provider="anthropic",
        to_model="opus[1m]",
        key="work:w8",
    )
    telemetry.arm(("work:w8",))
    telemetry.settled(probe, key="work:w8", ok=True)
    telemetry.first_reply(("work:w8",), {"usage": {"input_tokens": 111}}, provider="anthropic")
    assert "input 111" in lines.lines[-1]
    assert not telemetry.awaiting("work:w8")


def test_a_switch_that_fails_stops_waiting_even_when_registered_early(lines):
    telemetry = SwitchTelemetry(_Clock())
    probe = telemetry.begin(
        path="live",
        from_provider="anthropic",
        from_model="sonnet[1m]",
        to_provider="anthropic",
        to_model="opus[1m]",
        key="work:w9",
    )
    telemetry.settled(probe, key="work:w9", ok=False, detail="refused")
    assert not telemetry.awaiting("work:w9")


def test_keys_and_window_accessor():
    driver = object()
    assert telemetry_key("w1", driver) == "work:w1"
    assert telemetry_key("", driver) == f"driver:{id(driver)}"
    window = SimpleNamespace()
    first = switch_telemetry.for_window(window)
    assert switch_telemetry.for_window(window) is first


def _gpt_work(tmp_path):
    store = WorkStore(tmp_path / "work" / "work.db")
    coord = WorkCoordinator(store)
    work = coord.ensure_work(cwd="/repo", lead_provider="anthropic", objective="Ship it")
    coord.enable_continuity(work.work_id)
    claude = coord.bind_participant(
        work.work_id, "anthropic", native_id="claude-1", model="opus[1m]"
    )
    coord.ensure_initial_work_leg(
        work.work_id, provider="anthropic", model="opus[1m]", native_session_id="claude-1"
    )
    claude_drv = SimpleNamespace(model="opus[1m]")
    tag_driver(claude_drv, claude)
    coord.record_user_message(claude_drv, "Fix the flaky upload test.")
    turn = Turn(role="assistant", model="opus[1m]")
    turn.text_parts.append("The upload test raced the temp dir cleanup; fixed.")
    coord.record_turn(claude_drv, turn)
    coord.select_lead(work.work_id, "openai")
    coord.activate_model_binding(work.work_id, "openai", model="gpt-6.2-sol")
    gpt = coord.bind_participant(work.work_id, "openai", native_id="thr-1", model="gpt-6.2-sol")
    gpt_drv = SimpleNamespace(model="gpt-6.2-sol")
    tag_driver(gpt_drv, gpt)
    return store, coord, work, gpt_drv


def _prepare(coord, work, text):
    return coord.prepare_prompt(
        work_id=work.work_id, provider="openai", model="gpt-6.2-sol", text=text, goal=None
    )


def test_a_committed_steer_capsule_is_not_delivered_again(tmp_path):
    store, coord, work, gpt_drv = _gpt_work(tmp_path)
    try:
        steered = _prepare(coord, work, "also check the tests")
        assert isinstance(steered, PreparedPrompt)
        assert steered.pending_capsule is not None
        assert "temp dir cleanup" in steered.text

        coord.acknowledge_steer_capsule(gpt_drv, steered.pending_capsule)

        following = _prepare(coord, work, "and update the changelog")
        text = following.text if isinstance(following, PreparedPrompt) else following
        assert "temp dir cleanup" not in text
        assert getattr(following, "pending_capsule", None) is None
    finally:
        store.close()


def test_without_the_commit_the_same_delta_is_sent_again(tmp_path):
    # The behaviour the steer used to have: nothing commits the cursor.
    store, coord, work, _gpt_drv = _gpt_work(tmp_path)
    try:
        first = _prepare(coord, work, "also check the tests")
        second = _prepare(coord, work, "and update the changelog")
        assert first.pending_capsule is not None and second.pending_capsule is not None
        assert first.pending_capsule.manifest.get("baseline_acked_seq") == (
            second.pending_capsule.manifest.get("baseline_acked_seq")
        )
        assert "temp dir cleanup" in second.text
    finally:
        store.close()


def test_steer_commit_ignores_untagged_drivers_and_missing_capsules(tmp_path):
    store, coord, work, gpt_drv = _gpt_work(tmp_path)
    try:
        coord.acknowledge_steer_capsule(SimpleNamespace(), object())
        coord.acknowledge_steer_capsule(gpt_drv, None)
        still = _prepare(coord, work, "anything")
        assert still.pending_capsule is not None
    finally:
        store.close()


def test_a_steer_accepted_after_a_model_switch_leaves_the_switch_alone(tmp_path):
    # The steer was prepared on gpt-6.2-sol; the user then switched the same
    # thread to gpt-6.2-astra before App Server confirmed the steer.
    store, coord, work, gpt_drv = _gpt_work(tmp_path)
    try:
        steered = _prepare(coord, work, "also check the tests")
        coord.activate_model_binding(work.work_id, "openai", model="gpt-6.2-astra")
        coord.append_work_leg(
            work.work_id,
            provider="openai",
            model="gpt-6.2-astra",
            native_session_id="thr-1",
            started_turn_index=4,
        )
        legs_before = [(leg.provider, leg.model) for leg in coord.list_work_legs(work.work_id)]

        coord.acknowledge_steer_capsule(gpt_drv, steered.pending_capsule)

        binding_model = store._conn.execute(
            "SELECT model FROM native_bindings WHERE native_id = 'thr-1'"
        ).fetchone()[0]
        assert binding_model == "gpt-6.2-astra"
        assert [(leg.provider, leg.model) for leg in coord.list_work_legs(work.work_id)] == legs_before
        following = _prepare(coord, work, "and update the changelog")
        assert getattr(following, "pending_capsule", None) is None
    finally:
        store.close()
