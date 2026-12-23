"""Unit tests for the Muse MSP driver (no real `muse serve` process)."""

from __future__ import annotations

import io
import json

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
from gi.repository import GLib  # noqa: E402

from helios.backend.agent_activity import MuseAgentActivityAdapter  # noqa: E402
from helios.backend.process.message_queue import MessageDelivery  # noqa: E402
from helios.backend.process.muse_driver import (  # noqa: E402
    MuseServeDriver,
    _normalize_tool,
    _translate_answers,
)
from helios.backend.process.streaming import StreamingAssistant  # noqa: E402

MODEL = "muse-wonder-1.0"


@pytest.fixture(autouse=True)
def drain_driver_callbacks():
    yield
    while GLib.MainContext.default().iteration(False):
        pass


class _FakeStdin:
    def __init__(self):
        self.writes = []

    def write(self, data):
        self.writes.append(data)
        return len(data)

    def flush(self):
        pass

    def close(self):
        pass

    def frames(self):
        return [json.loads(data.decode("utf-8")) for data in self.writes]


class _FakeProcess:
    def __init__(self):
        self.pid = 123457
        self.stdin = _FakeStdin()
        self.stdout = io.BytesIO()
        self.stderr = io.BytesIO()
        self.returncode = None

    def poll(self):
        return self.returncode


def _driver(tmp_path) -> MuseServeDriver:
    driver = MuseServeDriver(cwd=str(tmp_path), model=MODEL)
    driver._proc = _FakeProcess()
    driver._session_id = "session-1"
    driver._root_turn_id = "turn-1"
    driver._streaming = StreamingAssistant(model=MODEL)
    driver._is_busy = True
    return driver


def test_tool_names_normalize_to_helios_vocabulary():
    name, parsed = _normalize_tool("edit_file", {"path": "a.py", "find": "x", "replace": "y"})
    assert name == "Edit"
    assert parsed["file_path"] == "a.py"
    assert parsed["old_string"] == "x" and parsed["new_string"] == "y"
    assert _normalize_tool("bash", {"command": "ls"})[0] == "Bash"
    assert _normalize_tool("unknown_tool", {})[0] == "unknown_tool"


def test_agent_message_streams_and_reminders_stay_hidden(tmp_path):
    driver = _driver(tmp_path)
    driver._on_item({"itemId": "r1", "kind": "reminderChild", "turnId": "turn-1",
                     "status": "inProgress"}, terminal=False)
    driver._on_item({"itemId": "m1", "kind": "agentMessage", "turnId": "turn-1",
                     "status": "inProgress", "text": ""}, terminal=False)
    driver._on_delta({"itemId": "m1", "field": "text", "delta": "pong"})
    assert driver._agents == {}
    turn = driver._streaming.to_turn()
    assert turn.content and "pong" in turn.content[0].text


def test_subagent_lifecycle_feeds_dock_snapshot(tmp_path):
    driver = _driver(tmp_path)
    emitted = []
    driver.connect("agents-updated", lambda _d, snap: emitted.append(snap))
    driver._on_item({"itemId": "a1", "kind": "subagent", "turnId": "turn-1",
                     "status": "inProgress", "role": "reviewer",
                     "objective": "check auth", "subagentId": "sub-1"}, terminal=False)
    assert driver._agents["a1"]["status"] == "starting"
    driver._on_item({"itemId": "a1", "kind": "subagent", "turnId": "turn-1",
                     "status": "inProgress", "role": "reviewer"}, terminal=False)
    assert driver._agents["a1"]["status"] == "working"
    driver._on_item({"itemId": "a1", "kind": "subagent", "turnId": "turn-1",
                     "status": "completed", "role": "reviewer"}, terminal=True)
    assert driver._agents["a1"]["status"] == "complete"
    assert emitted  # dock was notified at every transition
    # The shared adapter must accept the snapshot unchanged.
    observations = MuseAgentActivityAdapter().observations(driver.observed_agent_snapshot())
    assert [(o.actor_id, o.status.value) for o in observations] == [("a1", "completed")]


def test_a_running_subagent_takes_a_message(tmp_path):
    driver = _driver(tmp_path)
    item = {"itemId": "a1", "kind": "subagent", "turnId": "turn-1", "status": "inProgress", "subagentId": "sub-1"}
    driver._on_item(item, terminal=False)
    assert driver.message_agent("a1", "Skip the tests")
    [frame] = driver._proc.stdin.frames()
    assert frame["method"] == "subagent/sendMessage"
    assert (frame["params"]["subagentId"], frame["params"]["body"]) == ("sub-1", "Skip the tests")
    # Muse leaves an agent that has answered "inProgress": the parent can still give it more work.
    driver._on_item({**item, "controlStatus": "resultReady"}, terminal=False)
    assert driver.observed_agent_snapshot()["a1"]["status"] == "complete" and not driver.background_task_rows
    driver._on_item({**item, "controlStatus": "running"}, terminal=False)
    assert [(key, agent["status"]) for key, agent in driver.observed_agent_snapshot().items()] == [
        ("a1", "complete"), ("a1+", "starting")]
    assert driver.message_agent("a1+", "One more thing")
    driver._on_item({**item, "controlStatus": "resultReady"}, terminal=False)
    assert driver.observed_agent_snapshot()["a1+"]["status"] == "complete"
    driver._on_item({"itemId": "w1", "kind": "workflow", "turnId": "turn-1", "status": "inProgress",
                     "workflowRunId": "run-1"}, terminal=False)
    assert not driver.message_agent("a1", "Too late") and not driver.message_agent("w1", "Not an agent")
    assert len(driver._proc.stdin.frames()) == 2


def test_workflow_children_become_actors(tmp_path):
    driver = _driver(tmp_path)
    driver._on_item({"itemId": "w1", "kind": "workflow", "turnId": "turn-1",
                     "status": "inProgress",
                     "children": [{"childId": "c1", "attempt": 1, "status": "completed",
                                   "failureKind": "boom", "label": "scan"}]},
                    terminal=False)
    # "completed" with a failureKind means the child failed (MSP rule).
    assert driver._agents["w1:c1:1"]["status"] == "error"


def _muse_approval(**more):
    once = {"choiceId": "yes", "label": "Allow once", "decision": "approved", "scope": "once"}
    return {"approvalId": "ap", "toolName": "bash", "rawArgs": json.dumps({
                "command": "make " + "x" * 200, "description": "Build the site"}),
            "currentRequirementId": {"approvalId": "ap", "sourceIndex": 0},
            "availableChoices": [once, {"acceptsFeedback": True, "choiceId": "no", "label": "Reject",
                                        "decision": "abort", "scope": "once"}], **more}


def _muse_ask(driver, params):
    asked = []
    handler = driver.connect("question-asked", lambda _d, payload, _token: asked.append(payload))
    driver._on_approval_requested(params)
    driver.disconnect(handler)
    return asked[0]


def _muse_decision(driver):
    return [frame["params"] for frame in driver._proc.stdin.frames() if frame.get("method") == "approval/decide"][-1]


def test_an_approval_shows_the_whole_action(tmp_path):
    driver = _driver(tmp_path)
    payload = _muse_ask(driver, _muse_approval())
    question = payload["questions"][0]
    assert question["question"] == "Allow Muse to run this command?\n\nBuild the site"
    assert question["options"] == ["Allow once", "Deny"] and payload["feedback"] == "Deny"
    assert payload["detail"]["text"] == "make " + "x" * 200
    assert payload["caption"] == f"Working directory: {tmp_path}"

    driver._agents["row"] = {"task_id": "child-1", "name": "scout"}
    payload = _muse_ask(driver, _muse_approval(
        approvalId="edit", toolName="edit_file", protectedWrite=True, subagentOrigin={"subagentId": "child-1"},
        rawArgs=json.dumps({"path": str(tmp_path / "a.py"), "find": "x = 1", "replace": "x = 2"})))
    assert payload["questions"][0]["question"] == "Allow Muse to edit a.py?"
    assert payload["caption"] == "Asked by subagent: scout.\nWrites to a file that Muse protects."
    assert "-x = 1\n+x = 2" in payload["detail"]["text"]

    payload = _muse_ask(driver, _muse_approval(
        approvalId="net", toolName="web_fetch", rawArgs="{}", subject={"kind": "network", "host": "example.test"}))
    assert payload["questions"][0]["question"] == "Allow Muse to connect to example.test?"


@pytest.mark.parametrize(("answer", "choice", "feedback"), [
    ("Allow once", "yes", None), ("Deny", "no", None), (None, "no", None),
    ("Use make clean", "no", "Use make clean"), ("Reject", "no", "Reject"),
])
def test_typed_words_travel_with_a_denial(tmp_path, answer, choice, feedback):
    driver = _driver(tmp_path)
    _muse_ask(driver, _muse_approval())
    driver.answer_question("ap", answer)
    decided = _muse_decision(driver)
    assert decided["choiceId"] == choice and decided.get("feedback") == feedback


def test_wider_grants_say_what_they_cover(tmp_path):
    driver = _driver(tmp_path)
    choices = _muse_approval()["availableChoices"] + [
        {"choiceId": "session", "label": "Yes, this session", "decision": "approvedForSession", "scope": "session",
         "rulePreview": "make *"},
        {"choiceId": "saved", "label": "Always allow", "decision": "approvedPolicyAmendment",
         "scope": "localPersistent"}]
    payload = _muse_ask(driver, _muse_approval(availableChoices=choices))
    assert payload["questions"][0]["options"] == ["Allow once", "Allow for this session", "Always allow", "Deny"]
    assert payload["grantScope"] == (
        "“Allow for this session” covers make * until this chat ends.\n"
        "“Always allow” covers requests like this from now on, and is saved to disk.")
    driver.answer_question("ap", "Allow for this session")
    assert _muse_decision(driver)["choiceId"] == "session"


def _parts(*argv, settled=0):
    return [{"argv": words.split(), "argvComplete": True, "position": number + 1, "totalStages": len(argv),
             "requirementId": {"approvalId": "ap", "sourceIndex": number},
             "resolution": {"kind": "allowOnce" if number < settled else "unresolved"}}
            for number, words in enumerate(argv)]


def _part(index, command="pwd; ls -la; date", **more):
    """What Muse 1.4.6 sends for one part of a compound command."""
    parts = command.split("; ")
    rule = f"Always allow in this workspace: {parts[index].split()[0]} ..."
    return _muse_approval(
        rawArgs=json.dumps({"command": command}), currentRequirementId={"approvalId": "ap", "sourceIndex": index},
        subject={"kind": "shell", "command": command, "stages": _parts(*parts, settled=index)},
        availableChoices=[
            {"choiceId": "allow_once", "label": "Allow once", "decision": "approved", "scope": "once"},
            {"choiceId": "prefix", "label": rule, "rulePreview": rule, "decision": "approvedPolicyAmendment",
             "scope": "localPersistent"},
            {"acceptsFeedback": True, "choiceId": "abort", "label": "Reject", "decision": "abort", "scope": "once"},
        ], **more)


def _updated(driver, params):
    fields = ("approvalId", "availableChoices", "currentRequirementId", "subject", "sessionId")
    driver._dispatch_message({"method": "approval/updated", "params": {
        **{key: params[key] for key in fields if key in params}, "change": {"kind": "stageResolved"}}})


def _decisions(driver):
    return [(frame["params"]["requirementId"]["sourceIndex"], frame["params"]["choiceId"])
            for frame in driver._proc.stdin.frames() if frame.get("method") == "approval/decide"]


def _asked_by(driver):
    seen = []
    driver.connect("question-asked", lambda _d, payload, token: seen.append((token, payload)))
    driver.connect("interaction-resolved", lambda _d, token: seen.append((token, None)))
    return seen


def test_allow_once_holds_for_every_part_of_the_command_shown(tmp_path):
    driver = _driver(tmp_path)
    seen = _asked_by(driver)
    driver._on_approval_requested(_part(0))
    assert "part" not in seen[0][1]["caption"]
    driver.answer_question("ap", "Allow once")
    driver._on_approval_requested(_part(0))  # Muse announces each request twice
    _updated(driver, _part(1))
    _updated(driver, _part(1))
    _updated(driver, _part(2))
    assert _decisions(driver) == [(0, "allow_once"), (1, "allow_once"), (2, "allow_once")]
    assert len(seen) == 1
    # What follows is not the command that was shown: the user decides again.
    _updated(driver, _part(3, "pwd; ls -la; date; make install"))
    assert len(_decisions(driver)) == 3
    assert seen[-1][1]["detail"]["text"] == "pwd; ls -la; date; make install"


def test_a_lasting_rule_covers_one_part_and_muse_asks_about_the_next(tmp_path):
    driver = _driver(tmp_path)
    seen = _asked_by(driver)
    driver._on_approval_requested(_part(0))
    rule = "Always allow in this workspace: pwd ..."
    assert seen[0][1]["grantScope"] == (
        f"“{rule}” applies from now on, and is saved to disk. Muse then asks about the rest of the command.")
    driver.answer_question("ap", rule)
    _updated(driver, _part(1))
    # The window shows an id only once, so the first question is settled before the next.
    assert [(token, payload is None) for token, payload in seen] == [("ap", False), ("ap", True), ("ap", False)]
    assert seen[-1][1]["caption"].splitlines()[0] == "Muse asks about part 2 of 3: ls -la"
    assert "Always allow in this workspace: ls ..." in seen[-1][1]["questions"][0]["options"]
    driver.answer_question("ap", "Allow once")
    _updated(driver, _part(2))
    assert _decisions(driver) == [(0, "prefix"), (1, "allow_once"), (2, "allow_once")]


def test_an_open_dialog_gives_way_when_muse_moves_on(tmp_path):
    driver = _driver(tmp_path)
    seen = _asked_by(driver)
    driver._on_approval_requested(_part(0))
    _updated(driver, _part(1))
    # The first dialog offered a rule for pwd, which no longer applies.
    assert [payload is None for _token, payload in seen] == [False, True, False]
    driver.answer_question("ap", "Always allow in this workspace: pwd ...")
    assert _decisions(driver) == [(1, "abort")]
    driver._finish_turn("completed")
    _updated(driver, _part(2))
    assert len(_decisions(driver)) == 1


def test_an_answer_that_muse_refuses_is_asked_for_again(tmp_path):
    driver = _driver(tmp_path)
    seen = _asked_by(driver)
    driver._on_approval_requested(_part(0))

    def refuse():
        driver._dispatch_message({"id": driver._rpc_seq, "error": {"code": -32602, "message": "try again"}})

    driver.answer_question("ap", "Allow once")
    refuse()
    assert [payload is None for _token, payload in seen] == [False, True, False]
    # Muse has moved on by the time the refusal arrives, and that answer stands.
    driver.answer_question("ap", "Allow once")
    first = driver._rpc_seq
    _updated(driver, _part(1))
    driver._dispatch_message({"id": first, "error": {"code": -32052, "message": "stale"}})
    assert len(seen) == 3 and _decisions(driver)[-1] == (1, "allow_once")
    # Nobody is asked in this mode, so a refused answer must not start a loop.
    driver._permission_mode = "dontAsk"
    refuse()
    assert len(_decisions(driver)) == 3


def test_typed_words_survive_an_answer_that_muse_refuses(tmp_path):
    driver = _driver(tmp_path)
    seen = _asked_by(driver)
    driver._on_approval_requested(_part(0))
    driver.answer_question("ap", "Use make clean")
    driver._dispatch_message({"id": driver._rpc_seq, "error": {"code": -32602, "message": "try again"}})
    assert [payload and payload["feedbackText"] for _token, payload in seen] == ["", None, "Use make clean"]


def test_the_folder_of_one_call_is_the_one_shown(tmp_path):
    driver = _driver(tmp_path)
    payload = driver._approval_payload({
        "toolName": "bash", "rawArgs": '{"command": "rm -rf build", "workdir": "old"}'}, {"Deny": {}})
    assert payload["caption"] == f"Working directory: {tmp_path / 'old'}"


def test_approval_uses_question_dialog_and_decides(tmp_path):
    driver = _driver(tmp_path)
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))
    driver._on_approval_requested({
        "approvalId": "ap-1", "toolName": "bash",
        "currentRequirementId": {"approvalId": "ap-1", "sourceIndex": 0},
        "availableChoices": [
            {"choiceId": "yes", "label": "Allow once", "decision": "approved", "scope": "once"},
            {"choiceId": "no", "label": "Deny", "decision": "denied", "scope": "once"},
        ]})
    assert asked and asked[0][1] == "ap-1"
    driver.answer_question("ap-1", "Allow once")
    frames = driver._proc.stdin.frames()
    decide = [f for f in frames if f.get("method") == "approval/decide"]
    assert decide and decide[0]["params"]["choiceId"] == "yes"
    # An unrecognized answer denies instead of hanging.
    driver._on_approval_requested({
        "approvalId": "ap-2", "toolName": "bash",
        "currentRequirementId": {"approvalId": "ap-2", "sourceIndex": 0},
        "availableChoices": [
            {"choiceId": "yes", "label": "Allow once", "decision": "approved", "scope": "once"},
            {"choiceId": "no", "label": "Deny", "decision": "denied", "scope": "once"},
        ]})
    driver.answer_question("ap-2", None)
    decide2 = [f for f in driver._proc.stdin.frames()
               if f.get("method") == "approval/decide"][-1]
    assert decide2["params"]["choiceId"] == "no"


def test_translate_answers_shapes():
    prompt = {"questions": [
        {"id": "q1", "selection": {"mode": "single"}, "options": [{"label": "A"}]},
        {"id": "q2", "selection": {"mode": "multiple"},
         "options": [{"label": "X"}, {"label": "Y"}]},
    ]}
    rows = _translate_answers(prompt, {"0": {"answers": ["A"]}, "1": {"answers": ["X", "Y"]}})
    assert rows == [
        {"questionId": "q1", "selectedLabel": "A"},
        {"questionId": "q2", "selectedLabels": ["X", "Y"]},
    ]
    assert _translate_answers(prompt, None) is None
    assert _translate_answers({"questions": [{"id": "q", "selection": {"mode": "single"}}]}, "B") == [
        {"questionId": "q", "freeText": "B"}]


def test_user_input_dialog_roundtrip_retains_question_until_native_ack(tmp_path):
    from helios.widgets.question_dialog import _format_answers, _normalize_questions

    driver = _driver(tmp_path)
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))
    driver._on_user_input_requested({"userInputId": "prompt", "questions": [
        {"id": "which_url", "question": "Which URL?", "options": [{"label": "example.com/ops"}]},
        {"id": "details", "question": "Details?", "options": []},
    ]})
    payload, token = asked[0]
    answer = _format_answers(_normalize_questions(payload), [["example.com"], ["After login"]])
    driver.answer_question(token, answer)
    frame = driver._proc.stdin.frames()[-1]
    assert frame["method"] == "userInput/answer"
    assert frame["params"]["answers"] == [
        {"questionId": "which_url", "freeText": "example.com"},
        {"questionId": "details", "freeText": "After login"},
    ]
    assert token in driver._pending_inputs
    # A second click while delivery is pending must not mint another command.
    driver.answer_question(token, answer)
    assert len(driver._proc.stdin.frames()) == 1
    driver._dispatch_message({"id": frame["id"], "result": {"status": "accepted"}})
    assert token not in driver._pending_inputs
    assert driver.is_busy  # answering never releases the running Work


def test_rejected_answer_reopens_question_without_replaying(tmp_path):
    driver = _driver(tmp_path)
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))
    driver._on_user_input_requested({"userInputId": "prompt", "questions": [{"id": "q"}]})
    driver.answer_question("prompt", "an answer")
    frame = driver._proc.stdin.frames()[-1]
    driver._dispatch_message({"id": frame["id"], "error": {
        "code": -32057, "message": "answer is invalid for user input prompt"}})
    assert len(asked) == 2 and asked[-1][1] != "prompt"
    assert driver._input_presentations[asked[-1][1]] == "prompt"
    assert "did not accept" in asked[-1][0]["caption"]
    assert "prompt" in driver._pending_inputs
    assert driver._input_commands == {}
    assert len(driver._proc.stdin.frames()) == 1
    driver.answer_question("prompt", "stale answer")
    assert len(driver._proc.stdin.frames()) == 1
    driver.answer_question(asked[-1][1], "corrected answer")
    assert len(driver._proc.stdin.frames()) == 2
    assert driver._proc.stdin.frames()[-1]["params"]["userInputId"] == "prompt"


def test_long_answer_reopens_locally_without_cancelling_or_truncating(tmp_path):
    driver = _driver(tmp_path)
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))
    driver._on_user_input_requested({"userInputId": "prompt", "questions": [{"id": "q"}]})
    driver.answer_question("prompt", "x" * 501)
    assert len(asked) == 2 and "500" in asked[-1][0]["caption"]
    assert not driver._proc.stdin.frames()
    assert "prompt" in driver._pending_inputs


def test_cancel_waits_for_native_ack(tmp_path):
    driver = _driver(tmp_path)
    driver._on_user_input_requested({"userInputId": "prompt", "questions": [{"id": "q"}]})
    driver.answer_question("prompt", None)
    frame = driver._proc.stdin.frames()[-1]
    assert frame["method"] == "userInput/cancel"
    assert "prompt" in driver._pending_inputs
    driver._dispatch_message({"id": frame["id"], "result": {"status": "accepted"}})
    assert driver._pending_inputs == {}


def test_settled_question_cannot_reopen_on_late_rejection(tmp_path):
    driver = _driver(tmp_path)
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))
    driver._on_user_input_requested({"userInputId": "prompt", "questions": [{"id": "q"}]})
    driver.answer_question("prompt", "answer")
    frame = driver._proc.stdin.frames()[-1]
    driver._dispatch_message({"method": "userInput/settled", "params": {
        "sessionId": "session-1", "userInputId": "prompt"}})
    driver._dispatch_message({"id": frame["id"], "error": {"code": -32057}})
    assert len(asked) == 1
    assert driver._pending_inputs == {}


def test_failed_answer_write_retains_prompt_without_automatic_replay(tmp_path, monkeypatch):
    driver = _driver(tmp_path)
    driver._on_user_input_requested({"userInputId": "prompt", "questions": [{"id": "q"}]})
    monkeypatch.setattr(driver, "_write", lambda _message: False)
    errors = []
    driver.connect("error", lambda _d, message: errors.append(message))
    driver.answer_question("prompt", "answer")
    assert "uncertain" in errors[-1]
    assert "prompt" in driver._pending_inputs
    assert driver.is_busy


def test_serve_args_follow_permission_mode():
    from helios.backend.process.muse_driver import MUSE_INTERACTIVE_ENV, serve_args

    assert "--disable-sandbox" in serve_args("muse-x", "bypassPermissions")
    assert "--disable-sandbox" not in serve_args("muse-x", "default")
    plan = serve_args("muse-x", "plan")
    assert "--disable-shell" in plan and "--disable-sandbox" not in plan
    assert {"META_API_KEY", "NORVI_TRACKER_API_TOKEN"} <= MUSE_INTERACTIVE_ENV



def test_session_bound_populates_tools_and_emits_capabilities(tmp_path, monkeypatch):
    from helios.backend import muse_env

    monkeypatch.setattr(
        muse_env,
        "list_mcp_servers",
        lambda: [{"name": "code-intel", "command": "python3", "args": []}],
    )
    driver = MuseServeDriver(cwd=str(tmp_path), model=MODEL)
    driver._proc = _FakeProcess()
    caps = []
    driver.connect("capabilities-updated", lambda _d, payload: caps.append(payload))
    driver._on_session_bound({"sessionId": "s-123", "modelId": MODEL, "workspaceRoot": str(tmp_path)})
    assert driver.init_tools
    assert driver.init_mcp_servers == [{"name": "code-intel", "status": "configured"}]
    assert caps and caps[0]["mcp_servers"] == [{"name": "code-intel", "status": "configured"}]


def test_reasoning_summary_survives_empty_updates_and_raw_text_fallback(tmp_path):
    driver = _driver(tmp_path)
    driver._on_item({"itemId": "rs", "kind": "reasoning", "turnId": "turn-1",
                     "status": "inProgress", "summary": []}, terminal=False)
    driver._on_delta({"itemId": "rs", "field": "summary.0", "delta": "Reading the "})
    driver._on_delta({"itemId": "rs", "field": "summary.0", "delta": "schema."})
    driver._on_delta({"itemId": "rs", "field": "summary.1", "delta": "Applying rules."})
    # An empty re-emission must not wipe the streamed parts.
    driver._on_item({"itemId": "rs", "kind": "reasoning", "turnId": "turn-1",
                     "status": "inProgress", "summary": []}, terminal=False)
    assert driver._blocks["rs"].text == "Reading the schema.\n\nApplying rules."
    # No summary, only committed raw text: show the raw text.
    driver._on_item({"itemId": "rt", "kind": "reasoning", "turnId": "turn-1",
                     "status": "completed", "summary": [], "text": "why"}, terminal=True)
    assert driver._blocks["rt"].text == "why"
    assert driver._blocks["rt"].type == "reasoning_summary"


def test_set_model_uses_native_session_set_model_without_respawn(tmp_path):
    driver = _driver(tmp_path)
    driver._is_busy = False
    driver._accepting_input = True
    driver._stopped = False
    outcomes = []
    assert driver.set_model("muse-wonder-full-1.0", lambda ok, detail: outcomes.append((ok, detail)))
    sent = driver._proc.stdin.frames()[-1]
    assert sent["method"] == "session/setModel"
    assert sent["params"]["sessionId"] == "session-1"
    assert sent["params"]["model"] == {"modelId": "muse-wonder-full-1.0"}
    assert outcomes == [] and driver.model == MODEL  # only the ack applies it
    driver._dispatch_message({"jsonrpc": "2.0", "id": sent["id"],
                            "result": {"commandId": "c", "status": "accepted"}})
    assert outcomes == [(True, "")] and driver.model == "muse-wonder-full-1.0"
    from helios.backend.model_catalog import ModelEntry
    driver.set_effort_catalog([ModelEntry(driver.model, "Muse", "Muse", reasoning_efforts=(("high", "High"),))])
    # Reasoning is a per-turn field: no RPC at all.
    assert driver.set_effort("high", lambda ok, _d: outcomes.append(ok))
    assert driver._effort == "high" and outcomes[-1] is True


def test_a_resumed_session_sends_nothing_ahead_of_a_message_in_its_checkpoint(tmp_path, monkeypatch):
    """It sent its queue once Muse had taken the model, and then refused the older message."""
    driver, sent = _driver(tmp_path), []
    driver._is_busy, driver._streaming, driver._accepting_input = False, None, True
    driver._startup_model = "muse-wonder-full-1.0"
    monkeypatch.setattr(driver, "_execution_block_reason", lambda: "")
    monkeypatch.setattr(driver, "send_user_text", lambda text: sent.append(text) or MessageDelivery("pending"))
    driver.queue_user_text("second")
    driver.queue_held = True
    driver._advance_startup()
    request = driver._proc.stdin.frames()[-1]
    driver._dispatch_message({"jsonrpc": "2.0", "id": request["id"], "result": {"status": "accepted"}})
    assert request["method"] == "session/setModel" and driver.model == "muse-wonder-full-1.0"
    assert sent == [] and len(driver.queued_messages()) == 1


def test_context_meter_gets_used_and_window_not_cumulative_tokens(tmp_path):
    """tokenUsage's cumulative (prompt, output) used to reach the meter as
    (used, window): "2k max, 100% used"."""
    driver = _driver(tmp_path)
    seen = []
    driver.connect("usage-updated", lambda _d, used, window: seen.append((used, window)))
    driver._dispatch_message({"jsonrpc": "2.0", "method": "session/tokenUsage", "params": {
        "usage": {"promptTokens": 5}, "cumulative": {"promptTokens": 90_000, "outputTokens": 2_000}}})
    assert seen == []
    driver._dispatch_message({"jsonrpc": "2.0", "method": "session/contextUsage", "params": {
        "usedTokens": 41_000, "windowTokens": 1_007_997, "pressure": "low"}})
    assert seen == [(41_000, 1_007_997)]
def test_context_and_subscription_usage_reach_the_meter(tmp_path):
    """Occupancy comes from session/contextUsage; cumulative token counts and
    the 5-hour/weekly percentages are not mistaken for (used, window)."""
    driver = _driver(tmp_path)
    usage, limits = [], []
    driver.connect("usage-updated", lambda _d, used, window: usage.append((used, window)))
    driver.connect("rate-limit-updated", lambda _d, row: limits.append(row))

    driver._dispatch_message({"method": "session/tokenUsage", "params": {
        "usage": {"inputTokens": 900, "outputTokens": 40},
        "cumulative": {"promptTokens": 5000, "outputTokens": 400, "totalTokens": 5400}}})
    assert usage == []
    driver._dispatch_message({"method": "session/contextUsage", "params": {
        "sessionId": "session-1", "usedTokens": 42_000, "windowTokens": 256_000,
        "pressure": "normal", "sourceRange": {}, "viewCursor": "c1"}})
    assert usage == [(42_000, 256_000)]

    driver._dispatch_message({"method": "usage/changed", "params": {
        "observedAtMs": 1, "tier": "pro",
        "window": {"usedPercent": 55, "resetsAtMs": 1_900_000_000_000, "windowDurationMins": 300},
        "weekly": {"usedPercent": 130, "resetsAtMs": 1_900_000_500_000}}})
    assert [(r["rateLimitType"], r["label"], r["usedPercent"], r["status"], r["resetsAt"]) for r in limits] == [
        ("muse_window", "5-hour usage", 55.0, "allowed", 1_900_000_000),
        ("muse_weekly", "Weekly usage", 100.0, "exceeded", 1_900_000_500),
    ]
    assert {r["provider"] for r in limits} == {"muse"}


def test_session_mcp_browser_is_offered_only_when_granted(tmp_path):
    from helios.backend import browser_tools

    driver = _driver(tmp_path)
    driver._session_id = ""
    browser_tools.publish("unix:path=/run/user/1000/bus")
    try:
        driver._begin_session()
        assert "config" not in driver._proc.stdin.frames()[-1]["params"]
        driver._session_mcp = True
        driver._begin_session()
        server = driver._proc.stdin.frames()[-1]["params"]["config"]["mcpServers"]["helios_browser"]
        assert server["transport"] == "stdio" and server["mode"] == "optional"
        assert browser_tools.session_for(server["args"][-1])[1] == "Muse"
    finally:
        browser_tools.publish("")


def test_background_workflow_and_host_initiated_continuation_turn(tmp_path):
    driver = _driver(tmp_path)
    driver._transcript.bind_thread("session-1")
    appended = []
    results = []
    bg_events = []
    statuses = []
    driver.connect("turn-appended", lambda _d, turn: appended.append(turn))
    driver.connect("result", lambda _d, res: results.append(res))
    driver.connect("background-tasks-changed", lambda _d, rows: bg_events.append(rows))
    driver.connect("turn-status-updated", lambda _d, st: statuses.append(st))

    # Turn 1 spawns a background workflow and finishes its foreground turn.
    driver._dispatch_message({
        "method": "item/started",
        "params": {
            "item": {
                "itemId": "w1",
                "kind": "workflow",
                "turnId": "turn-1",
                "status": "inProgress",
                "role": "review-council",
                "objective": "10-agent review",
                "workflowRunId": "wf-1",
            }
        },
    })
    assert driver.has_background_work is True
    assert driver.background_task_rows == [{
        "task_id": "wf-1",
        "task_type": "workflow",
        "description": "review-council — 10-agent review",
    }]

    # Simulate end of Turn 1 (no active attempt id in this unit fixture).
    driver._dispatch_message({
        "method": "turn/completed",
        "params": {"turnId": "turn-1", "terminal": "completed", "usage": {}},
    })
    assert driver.is_busy is False
    # Background workflow is still running between turns -> prevents idle reap / eviction.
    assert driver.has_background_work is True

    # Workflow finishes and wakes `muse serve` for a host-initiated continuation turn.
    driver._dispatch_message({
        "method": "item/completed",
        "params": {
            "item": {
                "itemId": "w1",
                "kind": "workflow",
                "turnId": "turn-1",
                "status": "completed",
                "role": "review-council",
                "workflowRunId": "wf-1",
            }
        },
    })
    assert driver._agents["w1"]["status"] == "complete"
    assert driver.has_background_work is False
    assert bg_events[-1] == []

    # Host-initiated continuation turn starts with no user execution_attempt_id.
    assert driver.execution_attempt_id == ""
    driver._dispatch_message({
        "method": "turn/started",
        "params": {"turnId": "turn-2"},
    })
    assert driver.is_busy is True
    assert driver._streaming is not None
    assert statuses[-1] == {"turnId": "turn-2", "status": "inProgress"}

    driver._dispatch_message({
        "method": "item/started",
        "params": {
            "item": {
                "itemId": "m2",
                "kind": "agentMessage",
                "turnId": "turn-2",
                "status": "inProgress",
                "text": "",
            }
        },
    })
    driver._dispatch_message({
        "method": "item/delta",
        "params": {
            "itemId": "m2",
            "field": "text",
            "delta": "All 10 review findings fixed and verified.",
        },
    })
    driver._dispatch_message({
        "method": "turn/completed",
        "params": {
            "turnId": "turn-2",
            "terminal": "completed",
            "usage": {"inputTokens": 1200, "outputTokens": 300},
        },
    })

    assert driver.is_busy is False
    assert len(appended) == 1
    assert "All 10 review findings fixed and verified." in appended[0].content[0].text
    assert results[-1]["subtype"] == "success"
    assert results[-1]["usage"] == {"input_tokens": 1200, "output_tokens": 300}


def test_turn_usage_is_written_to_the_mirror_for_context_restore(tmp_path):
    """A restored Muse session's context fill is read from the mirror's
    last assistant usage; without it the meter sat at 0 until a new turn."""
    import json as _json

    from helios.backend.projects import Project, Session
    from helios.backend.session_state import context_fill_for

    driver = _driver(tmp_path)
    driver._transcript.bind_thread("session-1")
    driver._dispatch_message({
        "method": "item/started",
        "params": {
            "item": {
                "itemId": "m1", "kind": "agentMessage", "turnId": "turn-1",
                "status": "inProgress", "text": "",
            }
        },
    })
    driver._dispatch_message({
        "method": "item/delta",
        "params": {"itemId": "m1", "field": "text", "delta": "done"},
    })
    driver._dispatch_message({
        "method": "turn/completed",
        "params": {
            "turnId": "turn-1", "terminal": "completed",
            "usage": {
                "inputTokens": 1200, "outputTokens": 300,
                "cacheReadTokens": 200,
            },
        },
    })

    path = driver._transcript._path()
    records = [_json.loads(line) for line in path.read_text().splitlines() if line]
    assistant = [r for r in records if r.get("type") == "assistant"]
    assert assistant[-1]["message"]["usage"] == {
        "input_tokens": 1200,
        "output_tokens": 300,
        "cache_read_input_tokens": 200,
    }
    session = Session(
        project=Project(dirname="-x", cwd=str(tmp_path), path=tmp_path),
        session_id="session-1", path=path, mtime=0.0, size=path.stat().st_size,
    )
    assert context_fill_for(session) == 1700


def test_mirror_usage_is_resident_context_not_turn_spend(tmp_path):
    """Each model step re-sends the whole context, so summing steps (plus
    cache reads the input already includes) showed 19.1M against a 1M
    window. The mirror must store the last step's occupancy; turn spend
    stays available separately as turn_usage."""
    import json as _json

    driver = _driver(tmp_path)
    driver._transcript.bind_thread("session-1")
    seen = []
    driver.connect("usage-updated", lambda _d, used, window: seen.append((used, window)))
    results = []
    driver.connect("result", lambda _d, result: results.append(result))
    driver._on_item({"itemId": "m1", "kind": "agentMessage", "turnId": "turn-1",
                     "status": "inProgress", "text": ""}, terminal=False)
    driver._on_delta({"itemId": "m1", "field": "text", "delta": "done"})
    for step in ({"inputTokens": 1000, "outputTokens": 10, "cacheReadTokens": 900},
                 {"inputTokens": 1500, "outputTokens": 20, "cacheReadTokens": 1400}):
        driver._dispatch_message({"method": "session/tokenUsage", "params": {"usage": step}})
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "turn-1", "terminal": "completed",
        "usage": {"inputTokens": 2500, "outputTokens": 30, "cacheReadTokens": 2300}}})

    path = driver._transcript._path()
    records = [_json.loads(line) for line in path.read_text().splitlines() if line]
    assistant = [r for r in records if r.get("type") == "assistant"]
    assert assistant[-1]["message"]["usage"] == {"input_tokens": 1500, "output_tokens": 20}
    assert results[-1]["usage"] == {"input_tokens": 1500, "output_tokens": 20}
    assert results[-1]["turn_usage"]["input_tokens"] == 2500
    assert seen and seen[-1][0] == 1500


def test_mirror_usage_prefers_counted_once_context_usage(tmp_path):
    import json as _json

    driver = _driver(tmp_path)
    driver._transcript.bind_thread("session-1")
    seen = []
    driver.connect("usage-updated", lambda _d, used, window: seen.append((used, window)))
    driver._on_item({"itemId": "m1", "kind": "agentMessage", "turnId": "turn-1",
                     "status": "inProgress", "text": ""}, terminal=False)
    driver._on_delta({"itemId": "m1", "field": "text", "delta": "done"})
    driver._dispatch_message({"method": "session/tokenUsage", "params": {
        "usage": {"inputTokens": 5000, "outputTokens": 10}}})
    driver._dispatch_message({"method": "session/contextUsage", "params": {
        "sessionId": "session-1", "usedTokens": 4200, "windowTokens": 256_000}})
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "turn-1", "terminal": "completed",
        "usage": {"inputTokens": 5000, "outputTokens": 10}}})

    path = driver._transcript._path()
    records = [_json.loads(line) for line in path.read_text().splitlines() if line]
    assistant = [r for r in records if r.get("type") == "assistant"]
    assert assistant[-1]["message"]["usage"] == {"input_tokens": 4200}
    assert seen[-1] == (4200, 256_000)


def test_open_tool_call_survives_turn_completion_as_background_work_and_settles_across_turns(tmp_path):
    driver = _driver(tmp_path)
    bg_events = []
    driver.connect("background-tasks-changed", lambda _d, rows: bg_events.append(rows))

    driver._dispatch_message({
        "method": "item/started",
        "params": {
            "item": {
                "itemId": "tc-1",
                "kind": "toolCall",
                "turnId": "turn-1",
                "status": "inProgress",
                "tool": "bash",
                "args": {"command": "pytest -q", "description": "Run test suite"},
            }
        },
    })
    # Foreground turn completes while tc-1 is still inProgress -> promoted to background work.
    driver._dispatch_message({
        "method": "turn/completed",
        "params": {"turnId": "turn-1", "terminal": "completed", "usage": {}},
    })
    assert driver.has_background_work is True
    assert driver.background_task_rows == [{
        "task_id": "tc-1",
        "task_type": "local_bash",
        "description": "Run test suite",
    }]

    # Even after a later turn starts, item/completed with the earlier turnId settles tc-1.
    driver._dispatch_message({
        "method": "turn/started",
        "params": {"turnId": "turn-2"},
    })
    driver._dispatch_message({
        "method": "item/completed",
        "params": {
            "item": {
                "itemId": "tc-1",
                "kind": "toolCall",
                "turnId": "turn-1",
                "status": "completed",
                "tool": "bash",
            }
        },
    })
    assert driver.has_background_work is False
    assert driver.background_task_rows == []
    assert bg_events[-1] == []


def test_session_goal_changed_emits_native_goal_updated(tmp_path):
    driver = _driver(tmp_path)
    goals = []
    driver.connect("native-goal-updated", lambda _d, payload: goals.append(payload))

    driver._dispatch_message({
        "method": "session/goalChanged",
        "params": {
            "sessionId": "session-1",
            "goal": {"goalId": "g-1", "objective": "Ship feature", "status": "active"},
        },
    })
    driver._dispatch_message({
        "method": "session/goalChanged",
        "params": {"sessionId": "session-1", "goal": None},
    })
    assert goals == [
        {"goal": {"goalId": "g-1", "objective": "Ship feature", "status": "active"}, "cleared": False},
        {"goal": None, "cleared": True},
    ]


def test_stale_terminal_does_not_finish_newer_continuation(tmp_path):
    driver = _driver(tmp_path)
    driver._root_turn_id = "continuation-2"
    results = []
    driver.connect("result", lambda _d, result: results.append(result))
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "turn-1", "terminal": "completed"}})
    assert driver.is_busy
    assert driver._streaming is not None
    assert not results


def test_continuation_transcript_failure_blocks_instead_of_claiming_saved(tmp_path):
    driver = _driver(tmp_path)
    driver._on_item({"itemId": "reply", "kind": "agentMessage", "text": "Done"}, terminal=True)
    class BrokenTranscript:
        def append_assistant(self, *args, **kwargs):
            raise OSError("disk full")
    driver._transcript = BrokenTranscript()
    appended, results = [], []
    driver.connect("turn-appended", lambda _d, turn: appended.append(turn))
    driver.connect("result", lambda _d, result: results.append(result))
    driver._finish_turn("completed")
    assert driver._accounting_failed
    assert not appended
    assert not results


def test_stop_interrupts_turn_without_killing_serve_then_cancelled_releases_attempt(
        tmp_path, monkeypatch):
    """Explicit Stop must let Muse emit its cancelled terminal.

    Killing `muse serve` right after `turn/interrupt` loses that terminal:
    Helios then reports an unconfirmed receipt and the Work stays blocked
    forever, so the chat never responds again.
    """
    driver = _driver(tmp_path)
    driver._accepting_input = True
    driver._execution_attempt_id = "attempt-1"
    driver._execution_dispatch_recorded = True  # accepted implies dispatched
    driver._accepted = True
    driver._accepted_turn_id = "turn-1"
    finished = []
    driver.set_execution_attempt_controller(
        None, lambda _d, aid, status, reason: finished.append((aid, status, reason)))
    kills = []
    monkeypatch.setattr("os.killpg", lambda pid, sig: kills.append((pid, sig)))
    monkeypatch.setattr(
        MuseServeDriver, "_reap_stopped", staticmethod(lambda proc: None))
    errors, results = [], []
    driver.connect("error", lambda _d, message: errors.append(message))
    driver.connect("result", lambda _d, result: results.append(result))

    driver.stop()

    assert [f.get("method") for f in driver._proc.stdin.frames()] == ["turn/interrupt"]
    assert kills == []
    assert driver._stopped is False
    assert driver.is_busy

    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "turn-1", "terminal": "cancelled"}})

    assert results[-1]["subtype"] == "aborted"
    assert finished == [("attempt-1", "aborted", "provider_result.aborted")]
    assert driver.execution_attempt_id == ""
    assert driver.is_busy is False
    assert driver.is_accepting_input
    assert errors == []


def test_second_stop_escalates_to_kill_when_interrupt_is_ignored(tmp_path, monkeypatch):
    import signal

    driver = _driver(tmp_path)
    kills = []
    monkeypatch.setattr("os.killpg", lambda pid, sig: kills.append((pid, sig)))
    monkeypatch.setattr(
        MuseServeDriver, "_reap_stopped", staticmethod(lambda proc: None))

    driver.stop()
    assert kills == []
    driver.stop()

    assert kills == [(driver._proc.pid, signal.SIGTERM)]
    assert driver._stopped is True


def test_stop_without_interrupt_and_idle_stop_still_kill_serve(tmp_path, monkeypatch):
    import signal

    kills = []
    monkeypatch.setattr("os.killpg", lambda pid, sig: kills.append((pid, sig)))
    monkeypatch.setattr(
        MuseServeDriver, "_reap_stopped", staticmethod(lambda proc: None))

    busy = _driver(tmp_path)
    busy.stop(interrupt=False)
    assert kills == [(busy._proc.pid, signal.SIGTERM)]
    assert busy._stopped is True
    # No interrupt frame on the teardown path.
    assert busy._proc.stdin.frames() == []

    idle = _driver(tmp_path)
    idle._is_busy = False
    idle.stop()
    assert kills[-1] == (idle._proc.pid, signal.SIGTERM)
    assert idle._stopped is True


def test_agent_updates_preserve_native_task_identity(tmp_path):
    driver = _driver(tmp_path)
    driver._on_item({"itemId": "w1", "kind": "workflow", "status": "inProgress",
                     "workflowRunId": "native-workflow"}, terminal=False)
    driver._on_item({"itemId": "w1", "kind": "workflow", "status": "inProgress"}, terminal=False)
    assert driver.background_task_rows[0]["task_id"] == "native-workflow"
    assert driver.stop_background_task("native-workflow")
    assert driver._proc.stdin.frames()[-1]["params"]["workflowRunId"] == "native-workflow"


def _held_startup_driver(tmp_path):
    """A resuming driver whose first prompt is held until session/resume binds."""
    driver = MuseServeDriver(cwd=str(tmp_path), model=MODEL, resume_session_id="session-1")
    driver._proc = _FakeProcess()
    log = {"dispatch": [], "accept": [], "finish": []}
    driver.set_execution_attempt_controller(
        lambda _d: ("attempt-1", ""),
        None,
        record_dispatch=lambda _d, aid, ev: log["dispatch"].append(
            (aid, ev.wire_prompt_text)),
        record_acceptance=lambda _d, aid, ev: log["accept"].append(
            (aid, ev.accepted_turn_id)),
        finish_with_evidence=lambda _d, aid, ev: log["finish"].append(
            (aid, ev.status, ev.reason_code, ev.queue_disposition)),
        record_contribution=lambda _d, turn: True,
    )
    assert driver.send_user_text("next step").pending
    return driver, log


def _bind_resumed_session(driver, tmp_path, model=MODEL):
    driver._pending_rpc[90] = "session/resume"
    driver._dispatch_message({"id": 90, "result": {"session": {
        "sessionId": "session-1", "modelId": model,
        "workspaceRoot": str(tmp_path), "tools": [], "mcpServers": []}}})


def _turn_starts(driver):
    return [f for f in driver._proc.stdin.frames() if f.get("method") == "turn/start"]


def test_host_turn_started_during_resume_is_not_the_held_prompt(tmp_path):
    """Resume can drain Muse's inbox and start a host turn before replying.

    Helios used to take that turn as acceptance of the prompt it had not sent
    yet. The session was not bound, so recording acceptance failed and the
    driver stayed blocked while its `muse serve` kept the session lock; the
    next send spawned a second server that Muse refused with "session ... is
    already in use".
    """
    driver, log = _held_startup_driver(tmp_path)
    errors = []
    driver.connect("error", lambda _d, message: errors.append(message))

    driver._dispatch_message({"method": "turn/started", "params": {"turnId": "host-1"}})
    assert not driver._accounting_failed
    assert log["accept"] == []
    assert driver.execution_attempt_id == "attempt-1"

    _bind_resumed_session(driver, tmp_path)
    assert driver.session_id == "session-1"
    assert driver.is_accepting_input
    assert driver.is_busy
    assert _turn_starts(driver) == []  # held until the host turn ends

    driver._on_item({"itemId": "m1", "kind": "agentMessage", "turnId": "host-1",
                     "status": "completed", "text": "Monitor ended."}, terminal=True)
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "host-1", "terminal": "completed"}})

    sent = _turn_starts(driver)
    assert len(sent) == 1
    assert sent[0]["params"]["input"][0]["text"] == "next step"
    assert log["dispatch"] == [("attempt-1", "next step")]
    assert log["finish"] == []  # the host turn did not settle the user's attempt

    driver._pending_rpc[91] = "turn/start"
    driver._dispatch_message({"id": 91, "result": {"turnId": "user-1"}})
    assert log["accept"] == [("attempt-1", "user-1")]
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "user-1", "terminal": "completed"}})
    assert log["finish"] == [
        ("attempt-1", "completed", "provider_result.success", "released")]
    assert errors == []


def test_a_held_prompt_refused_at_the_last_moment_frees_its_reservation(tmp_path):
    driver, log = _held_startup_driver(tmp_path)
    driver.set_execution_guard(lambda _d: "This Work is closed.")
    _bind_resumed_session(driver, tmp_path)
    assert _turn_starts(driver) == [] and not driver.is_busy
    assert log["finish"] == [("attempt-1", "aborted", "local_abort", "restored")]
    driver.set_execution_guard(None)
    assert driver.send_user_text("next step").accepted


def test_host_turn_that_ends_before_resume_reply_releases_prompt_on_bind(tmp_path):
    driver, log = _held_startup_driver(tmp_path)
    driver._dispatch_message({"method": "turn/started", "params": {"turnId": "host-1"}})
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "host-1", "terminal": "completed"}})
    assert log["finish"] == [] and _turn_starts(driver) == []

    _bind_resumed_session(driver, tmp_path)

    assert [f["params"]["input"][0]["text"] for f in _turn_starts(driver)] == ["next step"]
    assert not driver._accounting_failed


def test_stop_during_resume_host_turn_restores_held_prompt(tmp_path, monkeypatch):
    driver, log = _held_startup_driver(tmp_path)
    errors = []
    driver.connect("error", lambda _d, message: errors.append(message))
    kills = []
    monkeypatch.setattr("os.killpg", lambda pid, sig: kills.append((pid, sig)))
    driver._dispatch_message({"method": "turn/started", "params": {"turnId": "host-1"}})
    _bind_resumed_session(driver, tmp_path)

    driver.stop()
    assert driver._proc.stdin.frames()[-1]["method"] == "turn/interrupt"
    assert kills == []
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "host-1", "terminal": "cancelled"}})

    assert _turn_starts(driver) == []
    assert log["finish"] == [("attempt-1", "aborted", "local_abort", "restored")]
    assert driver.execution_attempt_id == ""
    assert driver.is_busy is False
    assert driver.is_accepting_input
    # The window returns an unaccepted prompt to the composer on this error.
    assert errors == [
        "Stopped before your message reached Muse. It is back in the composer."]


def test_send_while_resume_host_turn_holds_prompt_is_refused(tmp_path):
    driver, log = _held_startup_driver(tmp_path)
    driver._dispatch_message({"method": "turn/started", "params": {"turnId": "host-1"}})
    _bind_resumed_session(driver, tmp_path)

    assert driver.send_user_text("another").rejected
    assert driver.execution_attempt_id == "attempt-1"
    assert _turn_starts(driver) == []


def test_stop_that_loses_the_race_to_a_completed_host_turn_still_holds(tmp_path):
    """Stop interrupts the host turn, which may finish normally anyway."""
    driver, log = _held_startup_driver(tmp_path)
    errors = []
    driver.connect("error", lambda _d, message: errors.append(message))
    driver._dispatch_message({"method": "turn/started", "params": {"turnId": "host-1"}})
    _bind_resumed_session(driver, tmp_path)

    driver.stop()
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "host-1", "terminal": "completed"}})

    assert _turn_starts(driver) == []
    assert log["finish"] == [("attempt-1", "aborted", "local_abort", "restored")]
    assert errors == [
        "Stopped before your message reached Muse. It is back in the composer."]
    assert driver.is_busy is False


def test_failed_host_turn_restores_held_prompt_without_sending_it(tmp_path):
    driver, log = _held_startup_driver(tmp_path)
    errors = []
    busy_at_error = []
    driver.connect("error", lambda d, message: (
        errors.append(message), busy_at_error.append(d.is_busy)))
    driver._dispatch_message({"method": "turn/started", "params": {"turnId": "host-1"}})
    _bind_resumed_session(driver, tmp_path)

    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "host-1", "terminal": "failed", "error": {"message": "model overloaded"}}})

    assert _turn_starts(driver) == []
    assert log["finish"] == [("attempt-1", "aborted", "local_abort", "restored")]
    # One error, raised while idle, so the window restores the prompt once.
    assert errors == ["model overloaded"]
    assert busy_at_error == [False]
    assert driver.is_accepting_input


def test_cancelled_held_prompt_still_applies_requested_model(tmp_path, monkeypatch):
    driver, log = _held_startup_driver(tmp_path)
    monkeypatch.setattr("os.killpg", lambda pid, sig: None)
    driver._dispatch_message({"method": "turn/started", "params": {"turnId": "host-1"}})
    _bind_resumed_session(driver, tmp_path, model="muse-wonder-full-1.0")
    assert not [f for f in driver._proc.stdin.frames() if f.get("method") == "session/setModel"]

    driver.stop()
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "host-1", "terminal": "cancelled"}})

    switches = [f for f in driver._proc.stdin.frames() if f.get("method") == "session/setModel"]
    assert [f["params"]["model"]["modelId"] for f in switches] == [MODEL]
    assert _turn_starts(driver) == []


def test_held_prompt_switches_requested_model_before_it_is_sent(tmp_path):
    driver, log = _held_startup_driver(tmp_path)
    driver._dispatch_message({"method": "turn/started", "params": {"turnId": "host-1"}})
    _bind_resumed_session(driver, tmp_path, model="muse-wonder-full-1.0")
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "host-1", "terminal": "completed"}})

    frames = driver._proc.stdin.frames()
    switch = [f for f in frames if f.get("method") == "session/setModel"]
    assert len(switch) == 1 and _turn_starts(driver) == []
    driver._dispatch_message({"id": switch[0]["id"], "result": {"status": "accepted"}})

    assert [f["params"]["input"][0]["text"] for f in _turn_starts(driver)] == ["next step"]
    assert driver.model == MODEL


def _switching_after_host_turn(tmp_path):
    """Host turn done; the held prompt now waits for the requested model."""
    driver, log = _held_startup_driver(tmp_path)
    driver._dispatch_message({"method": "turn/started", "params": {"turnId": "host-1"}})
    _bind_resumed_session(driver, tmp_path, model="muse-wonder-full-1.0")
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "host-1", "terminal": "completed"}})
    switch = [f for f in driver._proc.stdin.frames() if f.get("method") == "session/setModel"]
    assert len(switch) == 1 and _turn_starts(driver) == []
    return driver, log, switch[0]["id"]


def test_stop_while_held_prompt_waits_for_model_switch_returns_it(tmp_path, monkeypatch):
    driver, log, switch_id = _switching_after_host_turn(tmp_path)
    errors = []
    driver.connect("error", lambda d, message: errors.append((message, d.is_busy)))
    kills = []
    monkeypatch.setattr("os.killpg", lambda pid, sig: kills.append(sig))

    driver.stop()
    driver._dispatch_message({"id": switch_id, "result": {"status": "accepted"}})

    assert _turn_starts(driver) == []
    assert not [f for f in driver._proc.stdin.frames() if f.get("method") == "turn/interrupt"]
    assert kills == []
    assert log["finish"] == [("attempt-1", "aborted", "local_abort", "restored")]
    assert errors == [(
        "Stopped before your message reached Muse. It is back in the composer.", False)]
    assert driver.model == MODEL
    assert driver.is_accepting_input


def test_host_turn_during_model_switch_does_not_accept_undispatched_prompt(tmp_path):
    driver, log, switch_id = _switching_after_host_turn(tmp_path)

    driver._dispatch_message({"method": "turn/started", "params": {"turnId": "host-2"}})
    assert not driver._accounting_failed and log["accept"] == []
    driver._dispatch_message({"id": switch_id, "result": {"status": "accepted"}})
    assert _turn_starts(driver) == [] and driver.is_busy

    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "host-2", "terminal": "completed"}})

    assert [f["params"]["input"][0]["text"] for f in _turn_starts(driver)] == ["next step"]
    assert log["finish"] == [] and not driver._accounting_failed


def test_host_turn_finished_before_resume_reply_is_saved_once_bound(tmp_path):
    import json as _json

    driver, log = _held_startup_driver(tmp_path)
    driver._dispatch_message({"method": "turn/started", "params": {"turnId": "host-1"}})
    driver._on_item({"itemId": "m1", "kind": "agentMessage", "turnId": "host-1",
                     "status": "completed", "text": "Monitor ended."}, terminal=True)
    driver._dispatch_message({"method": "turn/completed", "params": {
        "turnId": "host-1", "terminal": "completed"}})

    _bind_resumed_session(driver, tmp_path)

    records = [_json.loads(line) for line in
               driver._transcript._path().read_text().splitlines() if line]
    texts = [block.get("text") for r in records if r.get("type") == "assistant"
             for block in r["message"]["content"] if isinstance(block, dict)]
    assert "Monitor ended." in texts
    assert [f["params"]["input"][0]["text"] for f in _turn_starts(driver)] == ["next step"]


@pytest.mark.parametrize(
    ("mode", "expected_profile", "expected_approval"),
    [
        ("default", ":ask-me", "promptUnmatched"),
        ("acceptEdits", ":ask-me", "onRequest"),
        ("auto", ":auto-review", "onRequest"),
        ("bypassPermissions", ":unrestricted", "allowAll"),
        ("plan", ":read-only", "denyUnmatched"),
        ("dontAsk", ":ask-me", "denyUnmatched"),
    ],
)
def test_session_start_sends_matching_permission_profile_and_approval_mode(
    tmp_path, mode, expected_profile, expected_approval
):
    driver = MuseServeDriver(cwd=str(tmp_path), model=MODEL, permission_mode=mode)
    driver._proc = _FakeProcess()
    driver._begin_session()
    start = driver._proc.stdin.frames()[-1]
    assert start["method"] == "session/start"
    assert start["params"]["permissionProfile"] == expected_profile
    assert start["params"]["approvalMode"] == expected_approval


def test_resume_reconciles_legacy_permission_profile_before_sending_held_prompt(tmp_path):
    """A resumed Bypass session created with profileId=None must upgrade to
    :unrestricted before dispatching the turn so spawned subagents inherit
    allow_all/none instead of on_request/human."""
    driver = MuseServeDriver(
        cwd=str(tmp_path),
        model=MODEL,
        permission_mode="bypassPermissions",
        resume_session_id="session-1",
    )
    driver._proc = _FakeProcess()
    log = {"dispatch": [], "accept": [], "finish": []}
    driver.set_execution_attempt_controller(
        lambda _d: ("attempt-1", ""),
        None,
        record_dispatch=lambda _d, aid, ev: log["dispatch"].append((aid, ev.wire_prompt_text)),
        record_acceptance=lambda _d, aid, ev: log["accept"].append((aid, ev.accepted_turn_id)),
        finish_with_evidence=lambda _d, aid, ev: log["finish"].append(
            (aid, ev.status, ev.reason_code, ev.queue_disposition)),
        record_contribution=lambda _d, turn: True,
    )
    assert driver.send_user_text("run subagents").pending
    driver._pending_rpc[90] = "session/resume"
    driver._dispatch_message({"id": 90, "result": {"session": {
        "sessionId": "session-1",
        "modelId": MODEL,
        "workspaceRoot": str(tmp_path),
        "permissionState": {"profileId": None, "reviewerAuthority": "human"},
        "approvalMode": {"mode": "allowAll"},
        "tools": [],
        "mcpServers": [],
    }}})

    frames = driver._proc.stdin.frames()
    set_prof = [f for f in frames if f.get("method") == "session/setPermissionProfile"]
    assert len(set_prof) == 1
    assert set_prof[0]["params"]["profileId"] == ":unrestricted"
    assert _turn_starts(driver) == []
    assert driver.permission_change_pending is True

    driver._dispatch_message({"id": set_prof[0]["id"], "result": {"status": "accepted"}})

    assert driver.permission_change_pending is False
    assert [f["params"]["input"][0]["text"] for f in _turn_starts(driver)] == ["run subagents"]


def test_resume_reconciles_both_profile_and_approval_mode_and_fences_on_refusal(tmp_path):
    driver = MuseServeDriver(
        cwd=str(tmp_path),
        model=MODEL,
        permission_mode="bypassPermissions",
        resume_session_id="session-1",
    )
    driver._proc = _FakeProcess()
    finished = []
    driver.set_execution_attempt_controller(
        lambda _d: ("attempt-1", ""),
        None,
        finish_with_evidence=lambda _d, aid, ev: finished.append(
            (aid, ev.status, ev.reason_code, ev.queue_disposition)),
    )
    errors = []
    driver.connect("error", lambda _d, message: errors.append(message))
    assert driver.send_user_text("must not run on old profile").pending

    driver._pending_rpc[90] = "session/resume"
    driver._dispatch_message({"id": 90, "result": {"session": {
        "sessionId": "session-1",
        "modelId": MODEL,
        "workspaceRoot": str(tmp_path),
        "permissionState": {"profileId": ":ask-me", "reviewerAuthority": "human"},
        "approvalMode": {"mode": "promptUnmatched"},
    }}})
    set_prof = [f for f in driver._proc.stdin.frames() if f.get("method") == "session/setPermissionProfile"]
    assert len(set_prof) == 1
    driver._dispatch_message({
        "id": set_prof[0]["id"],
        "error": {"code": -32030, "message": "unrestricted disabled by policy"},
    })
    assert _turn_starts(driver) == []
    assert finished == [("attempt-1", "aborted", "local_abort", "restored")]
    assert not driver.is_accepting_input
    assert any("unrestricted disabled by policy" in msg for msg in errors)


def test_muse_live_set_permission_mode_updates_in_place_or_marks_restart(tmp_path):
    driver = _driver(tmp_path)
    driver._is_busy = False
    driver._accepting_input = True
    driver._streaming = None

    assert driver.permission_change_requires_restart("auto") is False
    assert driver.permission_change_requires_restart("dontAsk") is False
    assert driver.permission_change_requires_restart("bypassPermissions") is True
    assert driver.permission_change_requires_restart("plan") is True

    outcomes = []
    assert driver.set_permission_mode("auto", lambda ok, detail: outcomes.append((ok, detail)))
    f1 = driver._proc.stdin.frames()[-1]
    assert f1["method"] == "session/setPermissionProfile"
    assert f1["params"]["profileId"] == ":auto-review"
    driver._dispatch_message({"id": f1["id"], "result": {"status": "accepted"}})

    f2 = driver._proc.stdin.frames()[-1]
    assert f2["method"] == "session/setApprovalMode"
    assert f2["params"]["mode"] == "onRequest"
    driver._dispatch_message({"id": f2["id"], "result": {"status": "accepted"}})

    assert driver.permission_mode == "auto"
    assert outcomes == [(True, "")]
    assert driver.execution_restart_required is False

    # Step-2 failure after Step-1 mutation marks execution_restart_required.
    outcomes2 = []
    assert driver.set_permission_mode("dontAsk", lambda ok, detail: outcomes2.append((ok, detail)))
    f3 = driver._proc.stdin.frames()[-1]
    driver._dispatch_message({"id": f3["id"], "result": {"status": "accepted"}})
    f4 = driver._proc.stdin.frames()[-1]
    assert f4["method"] == "session/setApprovalMode"
    driver._dispatch_message({"id": f4["id"], "error": {"message": "mode rejected"}})
    assert driver.execution_restart_required is True
    assert outcomes2 == [(False, "mode rejected")]


@pytest.mark.parametrize("mode", ["plan", "dontAsk"])
def test_muse_non_interactive_modes_auto_deny_unexpected_approval(tmp_path, mode):
    driver = MuseServeDriver(cwd=str(tmp_path), model=MODEL, permission_mode=mode)
    driver._proc = _FakeProcess()
    driver._session_id = "session-1"
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))

    driver._on_approval_requested({
        "approvalId": "ap-1", "toolName": "bash",
        "currentRequirementId": {"approvalId": "ap-1", "sourceIndex": 0},
        "availableChoices": [
            {"choiceId": "yes", "label": "Allow once", "decision": "approved"},
            {"choiceId": "no", "label": "Reject", "decision": "abort"},
        ],
    })

    assert asked == []
    decide = [f for f in driver._proc.stdin.frames() if f.get("method") == "approval/decide"]
    assert len(decide) == 1
    assert decide[0]["params"]["choiceId"] == "no"


@pytest.mark.parametrize("mode", ["default", "plan"])
def test_a_check_report_needs_no_approval(tmp_path, mode):
    driver = MuseServeDriver(cwd=str(tmp_path), model=MODEL, permission_mode=mode)
    driver._proc = _FakeProcess()
    driver._session_id = "session-1"
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))
    for number, tool in enumerate(("goal_report_check", "browser_type")):
        driver._on_approval_requested({
            "approvalId": f"ap-{number}", "toolName": f"mcp__helios_browser__{tool}",
            "currentRequirementId": {"approvalId": f"ap-{number}", "sourceIndex": 0},
            "availableChoices": [
                {"choiceId": "yes", "label": "Allow once", "decision": "approved", "scope": "once"},
                {"choiceId": "no", "label": "Reject", "decision": "abort", "scope": "once"},
            ],
        })
    # If Muse refuses the answer, the user is asked instead of Muse again.
    first = next(f for f in driver._proc.stdin.frames() if f.get("method") == "approval/decide")
    driver._dispatch_message({"id": first["id"], "error": {"code": -32602, "message": "try again"}})
    decided = [f["params"]["choiceId"] for f in driver._proc.stdin.frames() if f.get("method") == "approval/decide"]
    assert decided == (["yes"] if mode == "default" else ["yes", "no"])
    assert [token for _payload, token in asked] == (["ap-1", "ap-0"] if mode == "default" else [])
