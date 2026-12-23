from __future__ import annotations

import copy
import io
import json

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
from gi.repository import GLib  # noqa: E402

from helios.backend.process.kimi_driver import KimiAcpDriver, _normalize_tool  # noqa: E402
from helios.backend.process.message_queue import MessageDelivery
from helios.backend.process.streaming import StreamingAssistant  # noqa: E402

MODEL = "kimi-code/k3"


@pytest.fixture(autouse=True)
def drain_callbacks():
    yield
    while GLib.MainContext.default().iteration(False):
        pass


class _Stdin:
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
        return [json.loads(row) for row in self.writes]


class _Process:
    def __init__(self):
        self.pid = 4242
        self.stdin = _Stdin()
        self.stdout = io.BytesIO()
        self.stderr = io.BytesIO()
        self.returncode = None

    def poll(self):
        return self.returncode


def _driver(tmp_path, monkeypatch=None):
    driver = KimiAcpDriver(cwd=str(tmp_path), model=MODEL)
    driver._proc = _Process()
    driver._session_id = "session_kimi"
    driver._accepting_input = True
    driver._root_turn_id = "acp-prompt-7"
    driver._execution_attempt_id = "attempt-1"
    driver._streaming = StreamingAssistant(model=MODEL)
    driver._is_busy = True
    if monkeypatch is not None:
        monkeypatch.setattr(driver, "_accept_prompt", lambda _id: True)
    return driver


def _let_turns_end(driver, monkeypatch):
    for save in ("_record_execution_contribution", "_finish_execution_with_evidence"):
        monkeypatch.setattr(driver, save, lambda _record: True)


def _answer(driver, answer):
    """Answer the one dialog that is open."""
    token, = driver._pending_requests
    driver.answer_question(token, answer)


def test_resume_binds_requested_id_when_response_omits_it(tmp_path):
    driver = KimiAcpDriver(cwd=str(tmp_path), model=MODEL, resume_session_id="session_resume")
    driver._proc = _Process()
    driver._on_session_bound({"configOptions": []})
    assert driver.session_id == "session_resume"
    assert driver.is_accepting_input


def test_acp_message_and_thought_chunks_share_stream(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    driver._on_update({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Think"}})
    driver._on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Answer"}})
    blocks = driver._streaming.blocks
    assert [(b.type, b.text) for b in blocks] == [("thinking", "Think"), ("text", "Answer")]


def test_tool_call_and_update_create_one_card(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    driver._on_update({"sessionUpdate": "tool_call", "toolCallId": "call-1", "title": "Read file",
                       "kind": "read", "status": "in_progress", "rawInput": {"path": "a.py"}})
    driver._on_update({"sessionUpdate": "tool_call_update", "toolCallId": "call-1",
                       "status": "completed", "content": [{"type": "text", "text": "contents"}]})
    assert len(driver._streaming.blocks) == 1
    block = driver._streaming.blocks[0]
    assert block.tool_use_name == "Read"
    assert json.loads(block.tool_use_input_json)["file_path"] == "a.py"
    assert driver._tool_outputs["call-1"] == "contents"


def test_live_execute_and_nested_tool_content_normalize(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    driver._on_update({"sessionUpdate": "tool_call", "toolCallId": "shell-1",
                       "kind": "execute", "rawInput": {"command": "pwd"}})
    driver._on_update({"sessionUpdate": "tool_call_update", "toolCallId": "shell-1",
                       "content": [{"type": "content", "content": {"type": "text", "text": "ok"}}]})
    assert driver._streaming.blocks[0].tool_use_name == "Bash"
    assert driver._tool_outputs["shell-1"] == "ok"


def test_permission_answer_uses_native_outcome(tmp_path):
    driver = _driver(tmp_path)
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))
    driver._on_client_request({"id": 91, "method": "session/request_permission", "params": {
        "toolCall": {"title": "Run tests"}, "options": [
            {"optionId": "allow", "name": "Allow once", "kind": "allow_once"},
            {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
        ]}})
    driver.answer_question(asked[0][1], "Allow once")
    response = driver._proc.stdin.frames()[-1]
    assert response["id"] == 91
    assert response["result"]["outcome"] == {"outcome": "selected", "optionId": "allow"}


def test_dismissed_permission_cancels(tmp_path):
    driver = _driver(tmp_path)
    driver._on_client_request({"id": "x", "method": "session/request_permission", "params": {"options": []}})
    _answer(driver, None)
    assert driver._proc.stdin.frames()[-1]["result"]["outcome"]["outcome"] == "cancelled"


def _form_elicitation(request_id=55):
    return {"id": request_id, "method": "elicitation/create", "params": {
        "sessionId": "session_kimi", "toolCallId": "call-9", "mode": "form",
        "message": "Which region?\nWhat output?",
        "requestedSchema": {
            "type": "object",
            "properties": {
                "q0": {"type": "string", "title": "Region", "description": "Pick a deployment region.",
                       "oneOf": [{"const": "us", "title": "us"}, {"const": "eu", "title": "eu"}]},
                "q1": {"type": "array", "title": "Output", "minItems": 1,
                       "items": {"anyOf": [{"const": "json", "title": "json"},
                                           {"const": "table", "title": "table"}]}},
            },
            "required": ["q0", "q1"],
        }}}


def _ask_form(driver, request_id=55, **arguments):
    """Kimi streams the call before it asks, unless the turn is one that it started by itself."""
    _open_call(driver, "call-9", "AskUserQuestion", arguments)
    driver._dispatch_message(_form_elicitation(request_id))


def test_form_elicitation_preserves_question_ids_and_native_answer_types(tmp_path):
    driver = _driver(tmp_path)
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))
    driver._dispatch_message(_form_elicitation())

    (payload, token), = asked
    region, output = payload["questions"]
    assert region["id"] == "q0"
    assert region["header"] == "Region"
    assert region["question"] == "Which region?\n\nPick a deployment region."
    assert [option["label"] for option in region["options"]] == ["us", "eu"]
    assert region["allowOther"] is True
    assert output["id"] == "q1"
    assert output["multiSelect"] is True
    assert output["question"] == "What output?"
    assert not driver._proc.stdin.writes

    driver.answer_question(token, {"q0": {"answers": ["eu"]}, "q1": {"answers": ["json", "table"]}})
    response = driver._proc.stdin.frames()[-1]
    assert response["id"] == 55
    assert response["result"] == {
        "action": "accept", "content": {"q0": "eu", "q1": ["json", "table"]}}
    assert driver._pending_requests == {}


def test_custom_form_answers_become_one_complete_followup(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    _ask_form(driver)

    _answer(driver, {
        "q0": {"answers": ["teal"]},
        "q1": {"answers": ["json", "Annotated report"]},
    })

    stop, response = driver._proc.stdin.frames()[-2:]
    assert stop["method"] == "session/cancel" and "id" not in stop
    assert response["result"] == {"action": "cancel"}
    assert [text for _id, text in driver.queued_messages()] == [
        "Here are my answers:\n\n- **Which region?** teal\n- **What output?** json, Annotated report"]


def test_own_words_for_a_background_question_leave_its_turn_working(tmp_path, monkeypatch):
    """That turn goes on with other work, which a stop would end."""
    driver = _driver(tmp_path, monkeypatch)
    driver.queue_user_text("Then run the tests")
    _ask_form(driver, background=True)
    _answer(driver, {"q0": {"answers": ["teal"]}, "q1": {"answers": ["json"]}})
    assert [(frame["id"], frame["result"]) for frame in driver._proc.stdin.frames()] == [(55, {"action": "cancel"})]
    assert [text for _id, text in driver.queued_messages()] == [
        "Then run the tests", "Here are my answers:\n\n- **Which region?** teal\n- **What output?** json"]


def test_only_the_users_own_words_can_attach_a_file(tmp_path, monkeypatch):
    """Kimi's paths attach nothing: not later, not from a draft, not for the next provider."""
    from helios.backend.attachments import kimi_blocks, mentioned_images
    from helios.backend.continuity_capsule import extract_media_paths

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HELIOS_STATE_DIR", str(tmp_path / "state"))
    media = tmp_path / "state" / "media"
    media.mkdir(parents=True)
    shot, report, wanted = media / "shot.png", media / "my report.txt", tmp_path / "wanted.txt"
    request = _form_elicitation()
    request["params"]["message"] = f"Which region? @{shot} @~/state/media/shot.png\nWhat output?"
    offered = f'@"{report}"'
    request["params"]["requestedSchema"]["properties"]["q1"]["items"]["anyOf"][0]["const"] = offered
    driver = _driver(tmp_path)
    driver._dispatch_message(request)
    _answer(driver, {"q0": {"answers": [f"As in @{wanted}"]}, "q1": {"answers": [offered]}})
    (_id, text), = driver.queued_messages()
    assert text == (f"Here are my answers:\n\n- **Which region? @ {shot} @ ~/state/media/shot.png** As in @{wanted}\n"
                    f'- **What output?** @ "{report}"')
    for file in (shot, report, wanted):  # the first two appear while the answer waits
        file.write_text(file.name)
    for message in (text, f"{text}\n\nThen run the tests"):  # queued, and joined to a draft
        assert [block["resource"]["text"] for block in kimi_blocks(message)] == ["wanted.txt"]
        assert mentioned_images(message) == extract_media_paths(message) == []


def test_an_own_words_answer_keeps_kimis_names(tmp_path):
    request = _form_elicitation()
    request["params"]["message"] = "Which region? Ask me@example.com\nWhat output?"
    choices = ["@types/node", "/components/Button", "@/components/Button"]
    request["params"]["requestedSchema"]["properties"]["q1"]["items"]["anyOf"] = [
        {"const": choice} for choice in choices]
    driver = _driver(tmp_path)
    driver._dispatch_message(request)
    _answer(driver, {"q0": {"answers": ["teal"]}, "q1": {"answers": choices}})
    (_id, text), = driver.queued_messages()
    assert text == ("Here are my answers:\n\n- **Which region? Ask me@example.com** teal\n"
                    "- **What output?** @types/node, /components/Button, @ /components/Button")


@pytest.mark.parametrize("late", [True, False])
@pytest.mark.parametrize("streamed", [True, False])
def test_questions_of_several_lines_keep_their_identity(tmp_path, monkeypatch, streamed, late):
    questions = ["Which version?\nFor Linux.", "Which version?\nFor macOS."]
    request = _form_elicitation()
    request["params"].update(toolCallId="q", message="\n".join(questions))
    for field in request["params"]["requestedSchema"]["properties"].values():
        field["title"] = "Version"
        field.pop("description", None)
    driver = _driver(tmp_path, monkeypatch)
    if streamed:
        _open_call(driver, "q", "AskUserQuestion", {"questions": [{"question": text} for text in questions]})
    asked = []
    driver.connect("question-asked", lambda _d, payload, _token: asked.append(payload))
    driver._dispatch_message(request)
    payload, = asked
    if late:  # answered after its turn, when the arguments of the call are gone
        _let_turns_end(driver, monkeypatch)
        driver._finish_turn("completed")
        assert not driver._tool_args
        monkeypatch.setattr(driver, "_flush_user_queue", lambda: None)
    _answer(driver, {"q0": {"answers": ["latest"]}, "q1": {"answers": ["nightly"]}})
    (_id, text), = driver.queued_messages()
    if streamed:
        assert [row["question"] for row in payload["questions"]] == questions and not payload["caption"]
        assert text == ("Here are my answers:\n\n- **Which version? For Linux.** latest\n"
                        "- **Which version? For macOS.** nightly")
    else:  # it is unclear which line belongs to which field, so Kimi gets them all back
        assert payload["caption"] == "\n".join(questions)
        assert text == ("Here are my answers:\n\n" + "\n".join(questions)
                        + "\n\n- **Version** latest\n- **Version** nightly")


def test_a_padded_choice_goes_back_to_kimi_exactly_as_it_was_offered(tmp_path):
    request = _form_elicitation()
    request["params"]["requestedSchema"]["properties"]["q0"]["oneOf"] = [
        {"const": "us", "description": "East"}, {"const": "us ", "description": "West"}]
    driver = _driver(tmp_path)
    asked = []
    driver.connect("question-asked", lambda _d, payload, _token: asked.append(payload))
    driver._dispatch_message(request)
    assert [row["description"] for row in asked[0]["questions"][0]["options"]] == ["West"]  # one per name
    _answer(driver, {"q0": {"answers": ["us"]}, "q1": {"answers": ["json"]}})
    assert driver._proc.stdin.frames()[-1]["result"] == {
        "action": "accept", "content": {"q0": "us ", "q1": ["json"]}}
    assert driver.queued_messages() == []


def test_a_reused_request_id_never_swaps_what_the_user_answers(tmp_path):
    driver = _driver(tmp_path)
    asked, closed = [], []
    driver.connect("question-asked", lambda _d, _payload, token: asked.append(token))
    driver.connect("interaction-resolved", lambda _d, token: closed.append(token))
    request = {"id": 90, "method": "session/request_permission", "params": {
        "options": _OPTIONS, "toolCall": {"toolCallId": "a", "title": "Bash"}}}
    driver._on_client_request(request)
    driver._on_client_request(copy.deepcopy(request))
    assert (len(asked), closed, driver._proc.stdin.writes) == (1, [], [])

    other = copy.deepcopy(request)
    other["params"]["toolCall"]["toolCallId"] = "b"
    driver._on_client_request(other)
    assert len(asked) == 1 and closed == asked
    # No option of the first request, because its ID may mean something else in the second.
    response, = driver._proc.stdin.frames()
    assert response["id"] == 90 and "error" in response and "result" not in response

    driver._on_client_request(request)
    driver.answer_question(asked[0], "Allow once")  # a click that was already on its way
    assert len(driver._proc.stdin.frames()) == 1 and asked[1] != asked[0]
    _answer(driver, "Allow once")
    assert _outcome(driver) == {"outcome": "selected", "optionId": "approve_once"}


def test_numeric_and_text_request_ids_are_two_requests(tmp_path):
    driver = _driver(tmp_path)
    asked = []
    driver.connect("question-asked", lambda _d, _payload, token: asked.append(token))
    for request_id in (90, "90"):
        driver._on_client_request({"id": request_id, "method": "session/request_permission", "params": {
            "options": _OPTIONS, "toolCall": {"toolCallId": "a", "title": "Bash"}}})
    assert len(set(asked)) == 2
    for token, answer in zip(asked, ("Allow once", "Deny"), strict=True):
        driver.answer_question(token, answer)
    assert [(frame["id"], frame["result"]["outcome"]["optionId"]) for frame in driver._proc.stdin.frames()] == [
        (90, "approve_once"), ("90", "reject")]


@pytest.mark.parametrize("custom_answer", ["teal", "Skip"])
def test_permission_fallback_preserves_custom_answer_in_bypass(tmp_path, custom_answer):
    driver = _driver(tmp_path)
    driver._permission_mode = "bypassPermissions"
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append(payload))
    driver._on_client_request({"id": 77, "method": "session/request_permission", "params": {
        "toolCall": {"title": "AskUserQuestion", "content": [{
            "type": "content", "content": {"type": "text", "text": "Which color?"}
        }]},
        "options": [
            {"optionId": "q0_opt_0", "name": "Red", "kind": "allow_once"},
            {"optionId": "q0_skip", "name": "Skip", "kind": "reject_once"},
        ],
    }})

    payload = asked[0]
    assert payload["questions"][0]["allowOther"] is True
    assert [row["label"] for row in payload["questions"][0]["options"]] == ["Red"]
    assert not driver._proc.stdin.writes
    _answer(driver, custom_answer)
    assert driver._proc.stdin.frames()[-1]["result"]["outcome"]["outcome"] == "cancelled"
    text = driver.queued_messages()[0][1]
    assert text.endswith(f"- **Which color?** {custom_answer}")


def test_bypass_cancels_unrecognized_tool_approval_without_prompting(tmp_path):
    driver = _driver(tmp_path)
    driver._permission_mode = "bypassPermissions"
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append(payload))

    driver._on_client_request({"id": 79, "method": "session/request_permission", "params": {
        "toolCall": {"title": "Unknown future approval"},
        "options": [{"optionId": "reject", "name": "Reject", "kind": "reject_once"}],
    }})

    assert asked == []
    assert driver._proc.stdin.frames()[-1]["result"]["outcome"] == {"outcome": "cancelled"}


def test_dismissing_or_retiring_form_rejects_late_answers(tmp_path):
    driver = _driver(tmp_path)
    retired = []
    driver.connect("interaction-resolved", lambda _d, token: retired.append(token))
    driver._dispatch_message(_form_elicitation())
    _answer(driver, None)
    assert driver._proc.stdin.frames()[-1]["result"] == {"action": "cancel"}

    driver._dispatch_message(_form_elicitation(56))
    token, = driver._pending_requests
    driver._on_exit(0)
    driver.answer_question(token, {"q0": {"answers": ["eu"]}, "q1": {"answers": ["json"]}})
    assert retired == [token]
    assert len(driver._proc.stdin.frames()) == 1


@pytest.mark.parametrize(("ending", "stays"), [
    ("completed", True), ("cancelled", True), ("failed", True), ("cancelled", False), ("failed", False)])
def test_what_kimi_asks_in_the_background_outlives_its_turn(tmp_path, monkeypatch, ending, stays):
    """A late answer is the next message. A reply would start a turn that Kimi reports to nobody."""
    driver = _driver(tmp_path, monkeypatch)
    _let_turns_end(driver, monkeypatch)
    closed, sent = [], []
    driver.connect("interaction-resolved", lambda _d, token: closed.append(token))
    monkeypatch.setattr(driver, "send_user_text", lambda text: sent.append(text) or MessageDelivery("accepted"))
    _ask_form(driver, background=stays)
    assert not driver.has_background_work  # the turn itself is still running
    driver._finish_turn(ending)
    assert (closed == [], driver.has_background_work, sent) == (stays, stays, [])
    if not stays:
        return
    _answer(driver, {"q0": {"answers": ["eu"]}, "q1": {"answers": ["json"]}})
    assert sent == ["Here are my answers:\n\n- **Which region?** eu\n- **What output?** json"]
    assert driver._proc.stdin.frames() == []
    assert not driver.has_background_work


@pytest.mark.parametrize(("answer", "words"), [
    ({"q0": {"answers": ["teal"]}, "q1": {"answers": ["json"]}},
     ["Here are my answers:\n\n- **Which region?** teal\n- **What output?** json"]),
    (None, [])])
def test_own_words_or_a_dismissal_after_the_turn_send_no_reply_either(tmp_path, monkeypatch, answer, words):
    driver = _driver(tmp_path, monkeypatch)
    _let_turns_end(driver, monkeypatch)
    sent = []
    monkeypatch.setattr(driver, "send_user_text", lambda text: sent.append(text) or MessageDelivery("accepted"))
    _ask_form(driver, background=True)
    driver._finish_turn("completed")
    _answer(driver, answer)
    assert (driver._proc.stdin.frames(), sent) == ([], words)


@pytest.mark.parametrize("busy", [True, False])
@pytest.mark.parametrize(("region", "reply", "words"), [
    ("eu", {"action": "accept", "content": {"q0": "eu", "q1": ["json"]}}, []),
    ("teal", {"action": "cancel"}, ["Here are my answers:\n\n- **Which region?** teal\n- **What output?** json"]),
    (None, {"action": "cancel"}, [])])
def test_a_turn_that_kimi_started_itself_always_gets_its_reply(tmp_path, monkeypatch, busy, region, reply, words):
    """It reports neither that turn nor its calls, and waits in it until the reply comes."""
    driver = _driver(tmp_path, monkeypatch)
    _let_turns_end(driver, monkeypatch)
    sent = []
    monkeypatch.setattr(driver, "send_user_text", lambda text: sent.append(text) or MessageDelivery("accepted"))
    if not busy:
        driver._finish_turn("completed")
    driver._dispatch_message(_form_elicitation())
    _answer(driver, region and {"q0": {"answers": [region]}, "q1": {"answers": ["json"]}})
    frame, = driver._proc.stdin.frames()  # no session/cancel, which would stop other work
    assert (frame["id"], frame["result"]) == (55, reply)
    queued = [text for _id, text in driver.queued_messages()]  # until Kimi accepts what was sent
    assert (queued, sent) == (words, [] if busy else words)


@pytest.mark.parametrize("region", ["eu", "teal"])
def test_a_late_answer_leaves_the_next_turn_alone(tmp_path, monkeypatch, region):
    """A queued message can start a new turn while old questions are still open."""
    driver = _driver(tmp_path, monkeypatch)
    for request_id in (55, 56):
        _ask_form(driver, request_id, background=True)
    driver._root_turn_id = "acp-prompt-8"
    driver.queue_user_text("Then run the tests")
    for token, answer in zip(list(driver._pending_requests), (region, "us"), strict=True):
        driver.answer_question(token, {"q0": {"answers": [answer]}, "q1": {"answers": ["json"]}})
    assert driver._proc.stdin.frames() == []  # neither a reply nor session/cancel
    assert [text for _id, text in driver.queued_messages()] == ["Then run the tests", *(
        f"Here are my answers:\n\n- **Which region?** {answer}\n- **What output?** json" for answer in (region, "us"))]


@pytest.mark.parametrize("ending", ["completed", "failed", "own words"])
def test_a_background_agent_can_still_be_allowed_after_the_turn(tmp_path, monkeypatch, ending):
    """Kimi keeps it alive, also when own words for the turn's question stop the turn."""
    driver = _driver(tmp_path, monkeypatch)
    _let_turns_end(driver, monkeypatch)
    monkeypatch.setattr(driver, "send_user_text", lambda _text: MessageDelivery("accepted"))
    _ask(driver, "never-streamed", "Bash", *_rows("Requesting approval to Running: ls"))
    agent, = driver._pending_requests
    if ending == "own words":
        _ask_form(driver)
        question = list(driver._pending_requests)[1]
        driver.answer_question(question, {"q0": {"answers": ["teal"]}, "q1": {"answers": ["json"]}})
        ending = "cancelled"
    driver._finish_turn(ending)
    queued = driver.queued_messages()
    driver.answer_question(agent, "Allow once")
    assert _outcome(driver) == {"outcome": "selected", "optionId": "approve_once"}
    assert driver.queued_messages() == queued


# ── what Kimi Code 2.3.2 really sends ──

_OPTIONS = [
    {"optionId": "approve_once", "name": "Approve once", "kind": "allow_once"},
    {"optionId": "approve_always", "name": "Approve for this session", "kind": "allow_always"},
    {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
]


def _rows(*texts):
    return [{"type": "content", "content": {"type": "text", "text": text}} for text in texts]


def _say(driver, *texts, kind="agent_message_chunk"):
    for text in texts:
        driver._on_update({"sessionUpdate": kind, "content": {"type": "text", "text": text}})


def _open_call(driver, tool_id, name, arguments, *, kind="other"):
    """The native name first, then the arguments as growing JSON text."""
    streamed = json.dumps(arguments)
    driver._on_update({"sessionUpdate": "tool_call", "toolCallId": tool_id, "title": name,
                       "kind": kind, "status": "pending", "content": _rows("")})
    for text in (streamed[:1], streamed[:9], streamed):
        driver._on_update({"sessionUpdate": "tool_call_update", "toolCallId": tool_id,
                           "status": "in_progress", "content": _rows(text)})


def _run_call(driver, tool_id, title, arguments, output, *, kind="other", status="completed", raw=None):
    """Then a title for people beside the parsed arguments, then the result."""
    driver._on_update({"sessionUpdate": "tool_call_update", "toolCallId": tool_id, "title": title,
                       "kind": kind, "status": "in_progress", "rawInput": arguments,
                       "content": _rows(json.dumps(arguments))})
    driver._on_update({"sessionUpdate": "tool_call_update", "toolCallId": tool_id, "status": status,
                       "content": _rows(output), "rawOutput": output if raw is None else raw})


def _ask(driver, tool_id, name, *content, options=_OPTIONS, request_id=90):
    asked = []
    handler = driver.connect("question-asked", lambda _d, payload, _token: asked.append(payload))
    driver._on_client_request({"id": request_id, "method": "session/request_permission", "params": {
        "sessionId": "session_kimi", "options": options,
        "toolCall": {"toolCallId": tool_id, "title": name, "content": list(content)}}})
    driver.disconnect(handler)
    return asked[0]


def _outcome(driver):
    return driver._proc.stdin.frames()[-1]["result"]["outcome"]


def _shape(driver):
    return [(b.type, b.tool_use_name or b.text) for b in driver._streaming.blocks]


def test_narration_thoughts_and_answer_stay_separate(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    _say(driver, "I should read ", "it first.", kind="agent_thought_chunk")
    _say(driver, "Next, I'll read ", "the file.")
    _open_call(driver, "a", "Read", {"path": "a.py"}, kind="read")
    _run_call(driver, "a", "Reading a.py", {"path": "a.py"}, "x = 1", kind="read")
    _say(driver, "Now answer.", kind="agent_thought_chunk")
    _say(driver, "## Summary\n", "\nDone.")
    assert _shape(driver) == [
        ("thinking", "I should read it first."), ("commentary", "Next, I'll read the file."),
        ("tool_use", "Read"), ("thinking", "Now answer."), ("text", "## Summary\n\nDone."),
    ]


@pytest.mark.parametrize("finding", ["First line.\nSecond line.", "x" * 501])
def test_a_finding_before_a_tool_call_stays_in_the_answer(tmp_path, monkeypatch, finding):
    driver = _driver(tmp_path, monkeypatch)
    _say(driver, finding)
    _open_call(driver, "a", "Read", {"path": "a.py"})
    _say(driver, "Done.")
    assert [kind for kind, _ in _shape(driver)] == ["text", "tool_use", "text"]


def test_an_answer_split_by_a_thought_is_not_narration(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    _say(driver, "Part one.")
    _say(driver, "Hmm.", kind="agent_thought_chunk")
    _say(driver, "Part two.")
    assert [kind for kind, _ in _shape(driver)] == ["text", "thinking", "text"]


def test_card_keeps_the_native_name_and_never_shows_arguments_as_output(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    todos = {"todos": [{"title": "Read it", "status": "done"}]}
    streams, activity = [], []
    driver.connect("assistant-streaming", lambda _d, stream: streams.append(stream))
    driver.connect("activity-updated", lambda _d, event: activity.append(event))
    _open_call(driver, "t", "TodoList", todos)
    assert len(streams) == 4  # a busy provider never looks quiet
    assert activity == []  # "Thinking" would hide the call being written
    assert driver._tool_outputs == {}
    _run_call(driver, "t", "Updating todo list", todos, "Todo list updated.")
    block, = driver._streaming.blocks
    assert (block.tool_use_name, json.loads(block.tool_use_input_json)) == ("TodoWrite", todos)
    assert driver._tool_outputs == {"t": "Todo list updated."}


def test_picture_result_keeps_its_text_and_drops_the_bookkeeping(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    raw = [
        {"type": "text", "text": "Toolbar at 640 px"},
        {"type": "image_url", "imageUrl": {"url": "data:image/png;base64,iVBORw0KGgo="}},
        {"type": "text", "text": 'Original attachment saved at: "/x/media/a.png"\nAttachment reference: "k"\n'
                                 'Session-relative attachment: "media/a.png"\nMIME: "image/png"; size: 9 bytes.'},
    ]
    _open_call(driver, "m", "mcp__maple__preview", {"width": 640})
    _run_call(driver, "m", "mcp__maple__preview", {"width": 640}, json.dumps(raw), raw=raw)
    assert driver._tool_outputs["m"] == "Toolbar at 640 px"
    image, = driver._tool_images["m"]
    assert (image.media_type, image.data) == ("image/png", "iVBORw0KGgo=")


def test_other_attachments_keep_the_path_that_leads_to_them(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    saved = 'Original attachment saved at: "/x/media/a.pdf"\nMIME: "application/pdf"; size: 9 bytes.'
    _open_call(driver, "m", "mcp__maple__export", {})
    _run_call(driver, "m", "mcp__maple__export", {}, "[]", raw=[{"type": "text", "text": saved}])
    assert driver._tool_outputs["m"] == saved


def test_answered_question_reads_as_text(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    _open_call(driver, "q", "AskUserQuestion", {"questions": []})
    _run_call(driver, "q", "Asking user questions", {"questions": []},
              json.dumps({"answers": {"Which layout?": "Icons only"}}))
    assert driver._tool_outputs["q"] == "Which layout?\n    Icons only"


def test_subagent_is_listed_while_it_runs(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    arguments = {"description": "Inspect toolbar", "prompt": "Look", "subagent_type": "explore"}
    _open_call(driver, "s", "Agent", arguments)
    assert driver.observed_agent_snapshot() == {}
    driver._on_update({"sessionUpdate": "tool_call_update", "toolCallId": "s", "status": "in_progress",
                       "title": "Launching explore agent: Inspect toolbar", "rawInput": arguments})
    actor = driver.observed_agent_snapshot()["s"]
    assert (actor["name"], actor["role"], actor["status"]) == ("Inspect toolbar", "explore", "working")
    driver._on_update({"sessionUpdate": "tool_call_update", "toolCallId": "s", "status": "completed",
                       "content": _rows("done")})
    assert driver.observed_agent_snapshot() == {}


def test_compaction_is_a_notice_not_an_answer(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    notices = []
    driver.connect("context-compacted", lambda _d, payload: notices.append(payload))
    _say(driver, "Compacting conversation context...")
    _say(driver, "Compaction completed.\n- Messages compacted: 1,204\n- Tokens before: 180,500\n"
                 "- Tokens after: 21,040")
    _say(driver, "Done.")
    assert _shape(driver) == [("commentary", "Compacting conversation context..."), ("text", "Done.")]
    assert notices == [{"trigger": "auto", "pre_tokens": 180500, "post_tokens": 21040}]
    # Kimi announces only its own compactions. A manual one can end during the next turn.
    _say(driver, "Compaction completed.\n- Messages compacted: 2\n- Tokens before: 900\n- Tokens after: 80")
    assert notices[1]["trigger"] == "manual"


def test_a_cancelled_compaction_stays_out_of_the_answer(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    notices = []
    driver.connect("context-compacted", lambda _d, payload: notices.append(payload["trigger"]))
    said = ("Compacting conversation context...", "Compaction cancelled.",
            "Compaction is blocked by the current turn; retry when the turn is idle.")
    for text in (*said, "Done."):
        _say(driver, text)
    assert _shape(driver) == [*(("commentary", text) for text in said), ("text", "Done.")]
    _say(driver, "Compaction completed.\n- Messages compacted: 2\n- Tokens before: 900\n- Tokens after: 80")
    assert notices == ["manual"]


@pytest.mark.parametrize(("ending", "shown", "failed"), [
    ({"status": "completed"}, "", False),
    ({"status": "failed"}, "", True),
    ({"status": "failed", "rawOutput": [], "content": [{"type": "content", "content": {
        "type": "text", "text": "Denied"}}]}, "Denied", True),
    ({"status": "completed", "rawOutput": [
        {"type": "text", "text": "Preview ready"},
        {"type": "image_url", "imageUrl": {"url": "https://example.com/preview.png"}},
        {"type": "video_url", "videoUrl": {"url": "ms://upload-1"}},
    ]}, "Preview ready\nhttps://example.com/preview.png", False),
    (None, "The turn ended before this call finished.", True),
])
def test_a_call_never_stays_running_after_its_turn(tmp_path, monkeypatch, ending, shown, failed):
    driver = _driver(tmp_path, monkeypatch)
    turns = []
    monkeypatch.setattr(driver, "_record_execution_contribution", lambda turn: turns.append(turn) or True)
    monkeypatch.setattr(driver, "_finish_execution_with_evidence", lambda _evidence: True)
    _open_call(driver, "b", "Bash", {"command": "make"}, kind="execute")
    if ending:
        driver._on_update({"sessionUpdate": "tool_call_update", "toolCallId": "b", **ending})
    driver._finish_turn("completed" if ending else "cancelled")
    result, = turns[0].tool_results
    assert (result.content, result.is_error) == (shown, failed)


@pytest.mark.parametrize("reason", ["max_tokens", "refusal", "max_turn_requests"])
def test_a_turn_that_stops_early_says_so(tmp_path, monkeypatch, reason):
    """The error is also what returns queued messages to the composer."""
    driver = _driver(tmp_path, monkeypatch)
    monkeypatch.setattr(driver, "_finish_execution_with_evidence", lambda _evidence: True)
    errors = []
    driver.connect("error", lambda d, message: errors.append((message, d.is_busy, d.queued_messages())))
    qid = driver.queue_user_text("Next, please.")
    driver._pending_rpc[7] = "session/prompt"
    driver._dispatch_message({"id": 7, "result": {"stopReason": reason}})
    (message, busy, queued), = errors
    assert message.startswith("Kimi ") and not busy and queued == [(qid, "Next, please.")]


@pytest.mark.parametrize("reply", ["", "42"])
def test_a_message_that_kimi_swallows_says_so(tmp_path, monkeypatch, reply):
    """Kimi queues a prompt behind a turn of its own and ends it at once, without a word.

    What waits in the queue would vanish the same way, so it stays.
    """
    driver = _driver(tmp_path, monkeypatch)
    monkeypatch.setattr(driver, "_record_execution_contribution", lambda _turn: True)
    monkeypatch.setattr(driver, "_finish_execution_with_evidence", lambda _evidence: True)
    errors, results = [], []
    driver.connect("error", lambda _d, message: errors.append(message))
    driver.connect("result", lambda _d, result: results.append(result["subtype"]))
    monkeypatch.setattr(driver, "_flush_user_queue", lambda: errors.append("sent the queue"))
    if reply:
        _say(driver, reply)
    driver._pending_rpc[7] = "session/prompt"
    driver._dispatch_message({"id": 7, "result": {"stopReason": "end_turn"}})
    expected = "sent the queue" if reply else "Kimi ended the turn without a reply or visible work"
    assert ([message.partition(".")[0] for message in errors], results) == (
        [expected], ["success" if reply else "error"])


def test_a_refused_switch_to_plan_returns_kimi_to_its_mode(tmp_path):
    """Kimi enters plan mode only from its default mode, so it has left Auto by then."""
    driver = _driver(tmp_path)
    driver._is_busy, driver._permission_mode = False, "auto"
    told = []
    assert driver.set_permission_mode("plan", lambda ok, detail: told.append((ok, detail)))
    reset, change = driver._proc.stdin.frames()[-2:]
    assert (reset["method"], reset["params"]["modeId"]) == ("session/set_mode", "default")
    driver._dispatch_message({"id": reset["id"], "result": {}})
    driver._dispatch_message({"id": change["id"], "error": {"message": "Not now"}})
    back = driver._proc.stdin.frames()[-1]
    assert (back["method"], back["params"]["modeId"]) == ("session/set_mode", "yolo")
    assert told == [(False, "Not now")] and driver.permission_mode == "auto"
    assert driver._startup_mode_pending  # a prompt sent now waits for that
    driver._dispatch_message({"id": back["id"], "result": {}})
    assert not driver._startup_mode_pending


def _await_next_message(driver) -> list[str]:
    """Make the chat idle and return the list that collects what goes out."""
    sent: list[str] = []
    driver._is_busy, driver._permission_mode, driver._execution_attempt_id = False, "auto", ""
    driver.set_execution_attempt_controller(
        lambda _d: ("attempt-2", ""), None, record_acceptance=lambda *_: None,
        record_dispatch=lambda _d, _id, row: sent.append(row.wire_prompt_text))
    return sent


def test_a_message_queued_while_the_mode_returns_goes_out_once(tmp_path, monkeypatch):
    driver = _driver(tmp_path)
    _let_turns_end(driver, monkeypatch)
    sent = _await_next_message(driver)
    assert driver.set_permission_mode("plan")
    reset, change = driver._proc.stdin.frames()
    driver._dispatch_message({"id": reset["id"], "result": {}})
    driver._dispatch_message({"id": change["id"], "error": {"message": "Not now"}})
    back = driver._proc.stdin.frames()[-1]
    driver.queue_user_text("Then run the tests")
    driver._flush_user_queue()
    assert sent == [] and not driver.is_busy
    driver._dispatch_message({"id": back["id"], "result": {}})
    prompt = driver._proc.stdin.frames()[-1]
    driver._on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Done."}})
    driver._dispatch_message({"id": prompt["id"], "result": {"stopReason": "end_turn"}})
    assert (sent, driver.queued_messages(), driver.is_busy) == (["Then run the tests"], [], False)


def test_a_message_queued_before_the_first_prompt_waits_for_it(tmp_path):
    """A queued switch to Kimi sends its first message late and queues the others at once."""
    driver = _driver(tmp_path)
    sent = _await_next_message(driver)
    driver._startup_mode_pending, driver._pending_rpc["mode"] = True, "session/set_mode"
    driver.queue_user_text("Then run the tests")
    driver._dispatch_message({"id": "mode", "result": {}})
    assert sent == [] and not driver.is_busy and not driver._startup_mode_pending
    assert driver.send_user_text("Read Notes.md")
    assert sent == ["Read Notes.md"]
    assert [text for _qid, text in driver.queued_messages()] == ["Then run the tests"]


def test_command_approval_shows_the_whole_command(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    command = "python3 -m pytest -q tests && rm -rf ./build-output # " + "x" * 200
    _open_call(driver, "b", "Bash", {"command": command, "cwd": "/srv/maple", "run_in_background": True},
               kind="execute")
    payload = _ask(driver, "b", "Bash", *_rows(f"Requesting approval to Running: {command[:50]}…"))
    assert payload["presentation"] == "tool-approval"
    assert payload["detail"] == {"kind": "code", "title": "Command", "text": command}
    assert payload["caption"] == "Working directory: /srv/maple\nRuns in the background."
    assert payload["questions"][0]["question"] == "Allow Kimi to run this command?"
    assert payload["questions"][0]["options"] == ["Allow once", "Allow for this session", "Deny"]
    assert payload["grantScope"] == (
        "“Allow for this session” stops Kimi asking about this command in any folder, "
        "and about close variants, such as a leading ./ or other quotes.")


@pytest.mark.parametrize(("tool", "arguments", "covers"), [
    ("Read", {"path": "Notes.md"}, "of its path, such as other capital letters or quotes."),
    ("Write", {"path": "Notes.md"}, "of its path, such as other capital letters or quotes."),
    ("Edit", {"path": "Notes.md"}, "of its path, such as other capital letters or quotes."),
    ("Grep", {"pattern": "TODO"}, "variants, such as a leading ./ or other quotes."),
    ("Grep", {"pattern": "", "path": "docs"}, "about this tool, with any arguments."),
])
def test_a_session_approval_says_what_kimi_lets_through(tmp_path, monkeypatch, tool, arguments, covers):
    """Kimi 2.3.2 compares loosely, and stores an empty pattern as the whole tool."""
    driver = _driver(tmp_path, monkeypatch)
    _open_call(driver, "f", tool, arguments, kind="edit")
    assert _ask(driver, "f", tool, *_rows(f"Requesting approval to {tool}"))["grantScope"].endswith(covers)


@pytest.mark.parametrize(("tool", "covers"), [
    ("Bash", "this command in any folder"), ("Read", "reading this file"),
    ("Grep", "this tool, with any arguments"), ("WebFetch", "this tool, with any arguments"),
])
def test_an_approval_without_arguments_names_the_widest_grant(tmp_path, monkeypatch, tool, covers):
    """A sub-agent's request does not say whether the pattern or address is empty."""
    payload = _ask(_driver(tmp_path, monkeypatch), "never-streamed", tool, *_rows(f"Requesting approval to {tool}"))
    assert f"stops Kimi asking about {covers}" in payload["grantScope"]


@pytest.mark.parametrize(("answer", "option_id"), [
    ("Allow once", "approve_once"), ("Allow for this session", "approve_always"),
    ("Deny", "reject"), (None, "reject"),
])
def test_only_an_exact_choice_grants_a_tool(tmp_path, monkeypatch, answer, option_id):
    driver = _driver(tmp_path, monkeypatch)
    payload = _ask(driver, "b", "Bash", *_rows("Requesting approval to Running: ls"))
    assert not payload["feedback"]  # a sub-agent asks, and would not see the words
    _answer(driver, answer)
    assert _outcome(driver) == {"outcome": "selected", "optionId": option_id}
    assert driver.queued_messages() == []


@pytest.mark.parametrize("words", ["Use make clean", "approve_once", "Yes"])
def test_words_typed_into_an_approval_deny_it_and_go_out_next(tmp_path, monkeypatch, words):
    """Kimi's answer has no field for them, so its turn stops and they follow."""
    driver = _driver(tmp_path, monkeypatch)
    _open_call(driver, "b", "Bash", {"command": "rm -r build"}, kind="execute")
    assert _ask(driver, "b", "Bash", *_rows("Requesting approval to Running: rm"))["feedback"] == "Deny"
    _answer(driver, words)
    stop, reply = driver._proc.stdin.frames()
    assert stop["method"] == "session/cancel"
    assert reply["result"]["outcome"] == {"outcome": "selected", "optionId": "reject"}
    assert [text for _qid, text in driver.queued_messages()] == [words]


def test_a_name_never_borrows_a_fixed_label(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    payload = _ask(driver, "b", "Bash", options=[
        {"optionId": "grant", "name": "Deny", "kind": "allow_future"},
        {"optionId": "always", "name": "Always", "kind": "allow_always"},
        {"optionId": "wider", "name": "Allow once", "kind": "allow_always"},
        {"optionId": "later", "name": "Ask later", "kind": "defer"}])
    assert payload["questions"][0]["options"] == ["Allow for this session", "Ask later", "Deny"]
    _answer(driver, None)
    assert _outcome(driver) == {"outcome": "cancelled"}


def test_edit_approval_shows_the_change(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    _open_call(driver, "e", "Edit", {"path": "a.py", "old_string": "W = 840", "new_string": "W = 640",
                                     "replace_all": True}, kind="edit")
    payload = _ask(driver, "e", "Edit", {"type": "diff", "path": str(tmp_path / "a.py"),
                                         "oldText": "W = 840", "newText": "W = 640"},
                   *_rows("Requesting approval to Editing a.py"))
    assert payload["questions"][0]["question"] == "Allow Kimi to edit a.py?"
    assert payload["caption"] == "Changes every match in the file."
    assert payload["detail"]["kind"] == "diff"
    assert payload["detail"]["title"] == str(tmp_path / "a.py")
    assert "-W = 840\n+W = 640" in payload["detail"]["text"]


def test_write_approval_shows_content_kimi_leaves_out_of_the_request(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    (tmp_path / "notes.md").write_text("old")
    content = "\n".join(f"line {index}" for index in range(900))
    _open_call(driver, "w", "Write", {"path": "notes.md", "content": content}, kind="edit")
    payload = _ask(driver, "w", "Write", *_rows("Requesting approval to Writing notes.md"))
    assert payload["caption"] == f"Working directory: {tmp_path}\nReplaces the existing file."
    assert "+line 0\n" in payload["detail"]["text"] and "+line 899" in payload["detail"]["text"]

    _answer(driver, "Deny")
    _open_call(driver, "a", "Write", {"path": "notes.md", "content": "more", "mode": "append"}, kind="edit")
    payload = _ask(driver, "a", "Write", *_rows("Requesting approval to Writing notes.md"))
    assert payload["caption"].endswith("\nAdds to the end of the existing file.")


def test_other_tools_show_redacted_arguments(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    _open_call(driver, "m", "mcp__maple__preview", {"width": 640, "api_key": "fictional"})
    payload = _ask(driver, "m", "mcp__maple__preview", *_rows("Requesting approval to Approve mcp__maple__preview"))
    assert payload["questions"][0]["question"] == "Allow Kimi to use preview from maple?"
    assert '"width": 640' in payload["detail"]["text"]
    assert "fictional" not in payload["detail"]["text"]
    assert payload["grantScope"].endswith("this tool, with any arguments.")


def test_subagent_approval_says_it_only_has_a_summary(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    payload = _ask(driver, "never-streamed", "Bash", *_rows("Requesting approval to Running: ls"))
    assert payload["detail"] == {"kind": "code", "title": "Summary", "text": "Running: ls"}
    assert "may be cut short" in payload["caption"]
    assert "Working directory" not in payload["caption"]  # it may run elsewhere


def test_an_open_approval_already_names_its_action(tmp_path, monkeypatch):
    """Kimi repeats the arguments only after the answer, so the card said "Edit" and no more."""
    driver = _driver(tmp_path, monkeypatch)
    _open_call(driver, "e", "Edit", {"path": "/repo/src/app.py", "old_string": "a", "new_string": "b"}, kind="edit")
    assert json.loads(driver._blocks["e"].tool_use_input_json) == {}
    _ask(driver, "e", "Edit")
    assert json.loads(driver._blocks["e"].tool_use_input_json)["file_path"] == "/repo/src/app.py"


def test_a_title_is_never_shown_as_the_arguments(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    driver._on_update({"sessionUpdate": "tool_call", "toolCallId": "b", "title": "Running: rm -rf ./bui…",
                       "kind": "execute", "status": "in_progress"})
    payload = _ask(driver, "b", "Bash", *_rows("Requesting approval to Running: rm -rf ./bui…"))
    assert payload["detail"]["title"] == "Summary"


_PLAN_OPTIONS = [
    {"optionId": "plan_opt_0", "name": "Constant only", "kind": "allow_once"},
    {"optionId": "plan_opt_1", "name": "Constant and helper", "kind": "allow_once"},
    {"optionId": "plan_revise", "name": "Revise", "kind": "reject_once"},
    {"optionId": "plan_reject_and_exit", "name": "Reject and Exit", "kind": "reject_once"},
]
_PLAN_ROWS = _rows("Plan saved to: /home/example/.kimi-code/plans/p.md\n\n# Width\n\n1. Change it.",
                   "Requesting approval to Presenting plan and exiting plan mode")


def _submit_plan(driver, options=_PLAN_OPTIONS):
    """Kimi streams the main agent's call before it asks."""
    _open_call(driver, "p", "ExitPlanMode", {})
    return _ask(driver, "p", "ExitPlanMode", *_PLAN_ROWS, options=options)


def test_plan_review_shows_the_plan_and_its_approaches(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    driver._permission_mode = "plan"
    _open_call(driver, "p", "ExitPlanMode", {"options": [
        {"label": "Constant only", "description": "Smallest change."},
        {"label": "Constant and helper", "description": "Adds a helper."}]})
    payload = _ask(driver, "p", "ExitPlanMode", *_PLAN_ROWS, options=_PLAN_OPTIONS)
    text = payload["detail"]["text"]
    assert text.startswith("# Width") and "- **Constant only:** Smallest change." in text
    assert "Plan saved to" not in text and "Requesting approval" not in text
    assert (payload["presentation"], payload["feedback"], payload["suggested"]) == ("plan-review", "Revise", "")
    assert payload["approvalButtonLabels"] == {
        "Constant only": "Start: Constant only", "Constant and helper": "Start: Constant and helper"}

    single = [{"optionId": "plan_approve", "name": "Approve", "kind": "allow_once"}, *_PLAN_OPTIONS[2:]]
    payload = _ask(driver, "p", "ExitPlanMode", *_PLAN_ROWS, options=single, request_id=91)
    assert (payload["suggested"], payload["approvalButtonLabels"]) == ("Approve", {})


@pytest.mark.parametrize(("answer", "outcome", "mode", "queued"), [
    ("Constant and helper", {"outcome": "selected", "optionId": "plan_opt_1"}, "default", []),
    ("Reject and Exit", {"outcome": "selected", "optionId": "plan_reject_and_exit"}, "default", []),
    ("Revise", {"outcome": "selected", "optionId": "plan_revise"}, "plan", []),
    ("Keep the old name", {"outcome": "cancelled"}, "plan",
     ["Please change the plan:\n\nKeep the old name"]),
    (None, {"outcome": "cancelled"}, "plan", []),
])
def test_plan_answers_and_typed_changes(tmp_path, monkeypatch, answer, outcome, mode, queued):
    driver = _driver(tmp_path, monkeypatch)
    driver._permission_mode = "plan"
    modes = []
    driver.connect("permission-mode-changed", lambda _d, value: modes.append(value))
    _submit_plan(driver)
    _answer(driver, answer)
    assert _outcome(driver) == outcome
    assert driver.permission_mode == mode and modes == ([mode] if mode != "plan" else [])
    assert [text for _id, text in driver.queued_messages()] == queued


def test_words_about_a_plan_from_elsewhere_leave_the_running_turn_alone(tmp_path, monkeypatch):
    """Kimi streams no call for it: a sub-agent submits it, or a turn that Kimi started by itself."""
    driver = _driver(tmp_path, monkeypatch)
    driver.queue_user_text("Then run the tests")
    _ask(driver, "s", "ExitPlanMode", *_PLAN_ROWS, options=_PLAN_OPTIONS)
    _answer(driver, "Keep the old name")
    reply, = driver._proc.stdin.frames()  # and no session/cancel
    assert reply["result"]["outcome"] == {"outcome": "cancelled"}
    assert [text for _id, text in driver.queued_messages()] == [
        "Then run the tests", "Please change the plan:\n\nKeep the old name"]


def test_approving_a_plan_from_elsewhere_leaves_plan_mode_too(tmp_path, monkeypatch):
    """Ask still asks about every edit. Plan would decline them all."""
    driver = _driver(tmp_path, monkeypatch)
    driver._permission_mode = "plan"
    _ask(driver, "s", "ExitPlanMode", *_PLAN_ROWS, options=_PLAN_OPTIONS)
    _answer(driver, "Constant only")
    assert _outcome(driver) == {"outcome": "selected", "optionId": "plan_opt_0"}
    assert driver.permission_mode == "default"


@pytest.mark.parametrize("kind", ["reject_once", "reject_always"])
def test_an_approach_named_like_a_refusal_never_starts_the_work(tmp_path, monkeypatch, kind):
    driver = _driver(tmp_path, monkeypatch)
    driver._permission_mode = "plan"
    named = [{"optionId": "plan_opt_0", "name": " Revise", "kind": "allow_once"},
             {"optionId": "plan_revise", "name": "Revise", "kind": kind}]
    payload = _submit_plan(driver, named)
    assert [row["label"] for row in payload["questions"][0]["options"]] == ["Revise"]
    _answer(driver, "Revise")
    assert _outcome(driver) == {"outcome": "selected", "optionId": "plan_revise"}
    assert driver.permission_mode == "plan"


def test_edits_of_an_approved_plan_reach_the_user(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    driver._permission_mode = "plan"
    _submit_plan(driver)
    _answer(driver, "Constant only")
    _open_call(driver, "e", "Edit", {"path": "a.py", "old_string": "1", "new_string": "2"})
    assert _ask(driver, "e", "Edit", request_id=91)["presentation"] == "tool-approval"

    # The window saves the new mode through the setting itself, mid-turn.
    frames, saved = len(driver._proc.stdin.frames()), []
    assert driver.is_busy and driver.set_permission_mode("default", lambda *done: saved.append(done))
    assert saved == [(True, "")] and len(driver._proc.stdin.frames()) == frames


def test_an_approved_plan_leaves_other_permissions_alone(tmp_path, monkeypatch):
    # Kimi can plan by itself in any mode, and HOME stays read-only throughout.
    driver = _driver(tmp_path, monkeypatch)
    driver.connect("permission-mode-changed", lambda *_: pytest.fail("the mode must not change"))
    driver._permission_mode = "auto"
    _submit_plan(driver)
    _answer(driver, "Constant only")
    assert driver.permission_mode == "auto"

    monkeypatch.setattr("helios.backend.project_perms.is_home_cwd", lambda _cwd: True)
    driver._permission_mode = "plan"
    _submit_plan(driver)
    _answer(driver, "Constant only")
    assert driver.permission_mode == "plan"


@pytest.mark.parametrize(("ended", "sent"), [
    ("cancelled", "Please change the plan:\n\nKeep the old name"), ("stop", ""),
])
def test_typed_changes_stop_the_turn_and_go_first(tmp_path, monkeypatch, ended, sent):
    driver = _driver(tmp_path, monkeypatch)
    receipts, statuses = [], []
    monkeypatch.setattr(driver, "_record_execution_contribution", lambda _turn: True)
    monkeypatch.setattr(driver._transcript, "append_assistant", lambda *a, **kw: None)
    monkeypatch.setattr(driver, "_finish_execution_with_evidence", lambda e: receipts.append(e) or True)
    monkeypatch.setattr(driver, "_begin_execution_attempt", lambda **_kw: "")
    monkeypatch.setattr(driver, "_record_execution_dispatch", lambda _evidence: True)
    monkeypatch.setattr("os.killpg", lambda *_: None)
    driver.connect("turn-status-updated", lambda _d, payload: statuses.append(payload["status"]))
    shown, listed = [], []
    driver.connect("reply-queued", lambda _d, qid, text: shown.append((qid, text)))
    driver.connect("result", lambda d, _result: listed.append(len(d.queued_messages())))
    driver.queue_user_text("Then run the tests")
    driver._pending_rpc[7] = "session/prompt"
    _submit_plan(driver)
    _answer(driver, "Keep the old name")
    frames = driver._proc.stdin.frames()
    assert [frame.get("method") for frame in frames] == ["session/cancel", None]
    assert shown == driver.queued_messages()[:1]

    if ended == "stop":
        driver._stopped = True
    driver._dispatch_message({"id": 7, "result": {"stopReason": "cancelled"}})
    prompts = [frame for frame in driver._proc.stdin.frames() if frame.get("method") == "session/prompt"]
    assert [row["params"]["prompt"][0]["text"] for row in prompts] == ([sent] if sent else [])
    assert (receipts[0].status, receipts[0].queue_disposition, statuses) == ("aborted", "released", ["completed"])
    assert listed == [2]  # so the window knows that a waiting switch has to wait for the words
    assert [text for _id, text in driver.queued_messages()][-1] == "Then run the tests"


@pytest.mark.parametrize("end", ["mode refused", "stop", "exit"])
def test_unsent_first_prompt_returns_to_the_composer(tmp_path, monkeypatch, end):
    driver = KimiAcpDriver(cwd=str(tmp_path), model=MODEL)
    driver._proc = _Process()
    driver._proc.returncode = 0  # nothing to signal
    driver._execution_attempt_id = "attempt-1"
    driver._startup_pending_text = "first prompt"
    receipts = []

    def finish(evidence):
        receipts.append((evidence.evidence_type, evidence.queue_disposition))
        driver._execution_attempt_id = ""
        return True

    monkeypatch.setattr(driver, "_finish_execution_with_evidence", finish)
    driver._on_session_bound({"sessionId": "session_kimi", "configOptions": []})
    assert driver.is_busy and driver.send_user_text("second prompt").rejected
    if end == "mode refused":
        set_mode = driver._proc.stdin.frames()[-1]
        driver._dispatch_message({"id": set_mode["id"], "error": {"message": "mode blocked"}})
    elif end == "stop":
        driver.stop()
    else:
        driver._on_exit(0)
    assert receipts == [("local_abort", "restored")]
    assert not driver.is_busy
    assert not any(frame.get("method") == "session/prompt" for frame in driver._proc.stdin.frames())


@pytest.mark.parametrize("refusal", ["", "This Work is closed."])
def test_a_prompt_sent_before_the_mode_is_confirmed_waits_for_it(tmp_path, refusal):
    driver = KimiAcpDriver(cwd=str(tmp_path), model=MODEL)
    driver._proc = _Process()
    receipts, errors = [], []
    driver.set_execution_attempt_controller(
        lambda _d: ("attempt-1", ""), None,
        record_dispatch=lambda _d, _id, evidence: receipts.append(evidence.wire_prompt_text),
        finish_with_evidence=lambda _d, _id, evidence: receipts.append(evidence.evidence_type))
    # The window settles a waiting model switch on the error, so the reservation is gone by then.
    driver.connect("error", lambda d, message: errors.append((message, d.execution_attempt_id)))
    driver.connect("session-started", lambda d, *_: errors.append(d.send_user_text("/compact", with_context=False)))
    driver._on_session_bound({"sessionId": "session_kimi", "configOptions": []})
    assert errors.pop().rejected and errors.pop() == ("Kimi is still preparing this session.", "")
    assert driver.send_user_text("hello").pending and driver.is_busy

    set_mode, = driver._proc.stdin.frames()
    driver.set_execution_guard(lambda _d: refusal)
    driver._dispatch_message({"id": set_mode["id"], "result": {}})
    if refusal:  # nothing was sent, so nothing may keep the chat reserved
        assert (errors, receipts, driver.execution_attempt_id) == ([(refusal, "")], ["local_abort"], "")
        assert not driver.is_busy
        refusal = ""
        assert driver.send_user_text("hello").accepted
    prompt = driver._proc.stdin.frames()[-1]
    assert prompt["method"] == "session/prompt" and prompt["params"]["prompt"][0]["text"] == "hello"
    assert receipts[-1] == "hello" and driver.execution_attempt_id == "attempt-1"


def test_a_prompt_sent_while_the_session_binds_leaves_the_settings_changeable(tmp_path):
    driver = KimiAcpDriver(cwd=str(tmp_path), model=MODEL, effort="high")
    driver._proc = _Process()
    driver.set_execution_attempt_controller(
        lambda _d: ("attempt-1", ""), None, record_dispatch=lambda *_: None, finish_with_evidence=lambda *_: None)
    sent = []
    driver.connect("session-started", lambda d, *_: sent.append(d.send_user_text("hello")))
    driver._on_session_bound({"sessionId": "session_kimi", "configOptions": [
        {"id": "model", "currentValue": "kimi-code/other"}]})
    settings = driver._proc.stdin.frames()
    assert sent[0].pending and driver.is_busy
    assert [row["params"].get("value") for row in settings] == ["high", None, MODEL]
    for row in settings:
        driver._dispatch_message({"id": row["id"], "result": {}})
    assert [row["method"] for row in driver._proc.stdin.frames()[3:]] == ["session/prompt"]


def test_a_refused_queued_message_can_go_back_to_the_composer(tmp_path):
    # The window returns a queue only for an error outside the dispatch.
    driver = _driver(tmp_path)
    driver._is_busy, driver._execution_attempt_id = False, ""
    driver.set_execution_attempt_controller(lambda _d: ("", "The limit is reached."), None)
    errors = []
    driver.connect("error", lambda d, message: errors.append((d._queue_dispatch_in_progress, message)))
    driver.queue_user_text("Then run the tests")
    driver._flush_user_queue()
    assert errors == [(True, "The limit is reached."),
                      (False, "The queued message was not sent. It is back in the composer.")]


def test_startup_prompt_waits_for_permission_mode_ack(tmp_path, monkeypatch):
    driver = KimiAcpDriver(cwd=str(tmp_path), model=MODEL, permission_mode="bypassPermissions")
    driver._proc = _Process()
    driver._startup_pending_text = "start under Bypass"
    sent = []
    monkeypatch.setattr(driver, "send_user_text", lambda text, **kwargs: sent.append(text))

    driver._on_session_bound({"sessionId": "session_kimi", "configOptions": []})
    set_mode = driver._proc.stdin.frames()[-1]
    assert set_mode["method"] == "session/set_mode"
    assert set_mode["params"]["modeId"] == "yolo"
    assert sent == []

    driver._dispatch_message({"id": set_mode["id"], "result": {}})
    assert sent == ["start under Bypass"]


@pytest.mark.parametrize("model_first", [True, False])
def test_startup_prompt_waits_for_model_and_permission_acks_in_either_order(
        tmp_path, monkeypatch, model_first):
    driver = KimiAcpDriver(
        cwd=str(tmp_path), model=MODEL, permission_mode="bypassPermissions",
        resume_session_id="session_kimi",
    )
    driver._proc = _Process()
    driver._startup_pending_text = "resume under Bypass"
    sent = []
    monkeypatch.setattr(driver, "send_user_text", lambda text, **kwargs: sent.append(text))

    driver._on_session_bound({
        "sessionId": "session_kimi",
        "configOptions": [{"id": "model", "currentValue": "kimi-code/other"}],
    })
    frames = driver._proc.stdin.frames()
    mode = next(frame for frame in frames if frame.get("method") == "session/set_mode")
    model = next(frame for frame in frames if frame.get("method") == "session/set_config_option")
    assert sent == []

    first, second = (model, mode) if model_first else (mode, model)
    driver._dispatch_message({"id": first["id"], "result": {}})
    assert sent == []
    driver._dispatch_message({"id": second["id"], "result": {}})
    assert sent == ["resume under Bypass"]


def test_pre_turn_session_updates_do_not_record_turn_acceptance(tmp_path, monkeypatch):
    driver = KimiAcpDriver(cwd=str(tmp_path), model=MODEL, permission_mode="bypassPermissions")
    driver._proc = _Process()
    driver._session_id = "session_kimi"
    driver._execution_attempt_id = "attempt-start"
    capabilities = []
    errors = []
    driver.connect("capabilities-updated", lambda _d, payload: capabilities.append(payload))
    driver.connect("error", lambda _d, message: errors.append(message))
    monkeypatch.setattr(
        driver, "_record_execution_acceptance",
        lambda _evidence: pytest.fail("a session-level update must not accept a turn"),
    )

    driver._on_update({"sessionUpdate": "available_commands_update", "availableCommands": [
        {"name": "help", "description": "Show help"},
    ]})
    driver._on_update({"sessionUpdate": "current_mode_update", "currentModeId": "yolo"})

    assert errors == []
    assert not driver._accounting_failed
    assert capabilities[0]["commands"][0]["name"] == "help"


def test_dynamic_model_effort_and_mode_settings(tmp_path):
    driver = _driver(tmp_path)
    driver._is_busy = False
    assert driver.set_model("kimi-code/k3.1-pro")
    assert driver.set_effort("max")
    assert driver.set_permission_mode("plan")
    frames = [f for f in driver._proc.stdin.frames() if f["method"] == "session/set_config_option"]
    assert [f["params"]["configId"] for f in frames] == ["model", "thinking", "mode"]
    for frame, value in zip(frames, ("kimi-code/k3.1-pro", "max", "plan"), strict=True):
        driver._dispatch_message({"id": frame["id"], "result": {}})
        assert frame["params"]["value"] == value
    assert driver.model == "kimi-code/k3.1-pro"
    assert driver.effort_key == "max"
    assert driver.permission_mode == "plan"


def test_native_fork_emits_source_and_fork_ids(tmp_path):
    driver = _driver(tmp_path)
    driver._is_busy = False
    forks = []
    driver.connect("thread-forked", lambda _d, payload: forks.append(payload))
    assert driver.request_fork().pending
    request = driver._proc.stdin.frames()[-1]
    assert request["method"] == "session/fork"
    assert request["params"]["cwd"] == str(tmp_path)
    assert request["params"]["mcpServers"] == []
    driver._dispatch_message({"id": request["id"], "result": {"sessionId": "session_fork"}})
    assert forks == [{"source_thread_id": "session_kimi", "thread_id": "session_fork"}]


def test_session_forwards_healthy_estate_servers_past_a_refused_one(tmp_path, monkeypatch):
    from helios.backend import browser_tools, estate_config
    from helios.backend.process import kimi_driver

    monkeypatch.setattr(browser_tools, "server_entry", lambda *a, **k: None)
    monkeypatch.setattr(estate_config, "resolve_selected", lambda: (
        [estate_config.ServerConfig("dispatch", "/usr/bin/true")], {"retired": "no longer defined"}))
    warnings = []
    monkeypatch.setattr(kimi_driver._log, "warning", lambda message, *args: warnings.append(message % args))
    driver = _driver(tmp_path)
    driver._begin_session()
    request = driver._proc.stdin.frames()[-1]
    assert [row["name"] for row in request["params"]["mcpServers"]] == ["dispatch"]
    assert warnings == ["estate MCP server retired not forwarded to Kimi: no longer defined"]


@pytest.mark.parametrize("resume", [None, "session_kimi"])
def test_forwarded_mcp_servers_match_the_acp_stdio_shape(tmp_path, monkeypatch, resume):
    from helios.backend import browser_tools, estate_config

    monkeypatch.setattr(browser_tools, "server_entry",
                        lambda *a, **k: {"command": "/usr/bin/true", "args": ["--token", "fixture"]})
    monkeypatch.setattr(estate_config, "resolve_selected", lambda: (
        [estate_config.ServerConfig(browser_tools.MCP_SERVER_NAME, "/usr/bin/false"),
         estate_config.ServerConfig("dispatch", "/usr/bin/true")], {}))
    driver = _driver(tmp_path)
    driver._resume_session_id = resume
    driver._begin_session()
    driver._is_busy = False
    assert driver.request_fork().pending
    bound, forked = driver._proc.stdin.frames()[-2:]
    assert [bound["method"], forked["method"]] == ["session/resume" if resume else "session/new", "session/fork"]
    for request in (bound, forked):
        servers = request["params"]["mcpServers"]
        assert [row["name"] for row in servers] == [browser_tools.MCP_SERVER_NAME, "dispatch"]
        assert servers[0]["command"] == "/usr/bin/true"
        for row in servers:
            assert set(row) == {"name", "command", "args", "env"}
            assert row["env"] == [] and all(isinstance(arg, str) for arg in row["args"])


def test_plan_and_usage_updates(tmp_path, monkeypatch):
    driver = _driver(tmp_path, monkeypatch)
    plans = []
    usage = []
    driver.connect("plan-updated", lambda _d, payload: plans.append(payload))
    driver.connect("usage-updated", lambda _d, used, size: usage.append((used, size)))
    driver._on_update({"sessionUpdate": "plan", "entries": [{"content": "Test", "status": "in_progress"}]})
    driver._on_update({"sessionUpdate": "usage_update", "usage": {
        "usedTokens": 100, "size": 1000, "inputTokens": 70, "outputTokens": 30,
    }})
    assert plans[0]["plan"][0]["content"] == "Test"
    assert usage == [(100, 1000)]
    assert driver._turn_usage == {"input_tokens": 70, "output_tokens": 30}


def test_normalize_known_kimi_tools():
    assert _normalize_tool("edit", {"path": "a.py"})[0] == "Edit"
    assert _normalize_tool("bash", {"command": "pwd"})[0] == "Bash"


@pytest.mark.parametrize(
    ("mode", "expected_native"),
    [
        ("default", "default"),
        ("auto", "yolo"),
        ("bypassPermissions", "yolo"),
        ("plan", "plan"),
        ("dontAsk", "default"),
    ],
)
def test_resume_reconciles_kimi_mode_with_honest_native_mapping(tmp_path, mode, expected_native):
    driver = KimiAcpDriver(
        cwd=str(tmp_path),
        model=MODEL,
        permission_mode=mode,
        resume_session_id="session_resume",
    )
    driver._proc = _Process()
    driver._startup_pending_text = "go on"
    sent = []
    driver.send_user_text = lambda text, **_kw: sent.append(text)
    driver._on_session_bound({"configOptions": [{"id": "model", "currentValue": MODEL}]})
    set_modes = [f for f in driver._proc.stdin.frames() if f.get("method") == "session/set_mode"]
    # Kimi refuses plan mode while a resumed chat is still in it.
    expected = ["default", "plan"] if expected_native == "plan" else [expected_native]
    assert [frame["params"] for frame in set_modes] == [
        {"sessionId": "session_resume", "modeId": native} for native in expected]
    for frame in set_modes:
        assert sent == []
        driver._dispatch_message({"id": frame["id"], "result": {}})
    assert sent == ["go on"]


def test_kimi_set_permission_mode_preserves_helios_mode_and_rejects_accept_edits(tmp_path):
    driver = _driver(tmp_path)
    driver._is_busy = False

    rejected = []
    assert not driver.set_permission_mode("acceptEdits", lambda ok, detail: rejected.append((ok, detail)))
    assert rejected and rejected[0][0] is False

    for mode, expected_wire in (("auto", "yolo"), ("dontAsk", "default"), ("bypassPermissions", "yolo")):
        outcomes = []
        assert driver.set_permission_mode(mode, lambda ok, detail: outcomes.append((ok, detail)))
        frame = driver._proc.stdin.frames()[-1]
        assert frame["method"] == "session/set_config_option"
        assert frame["params"] == {"sessionId": "session_kimi", "configId": "mode", "value": expected_wire}
        driver._dispatch_message({"id": frame["id"], "result": {}})
        assert outcomes == [(True, "")]
        assert driver.permission_mode == mode

    assert driver.set_permission_mode("plan")
    assert [frame["params"].get("modeId") or frame["params"].get("value")
            for frame in driver._proc.stdin.frames()[-2:]] == ["default", "plan"]


def test_kimi_bypass_auto_allows_guard_prompts_while_keeping_elicitation_interactive(tmp_path):
    driver = KimiAcpDriver(cwd=str(tmp_path), model=MODEL, permission_mode="bypassPermissions")
    driver._proc = _Process()
    driver._session_id = "session_kimi"
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))

    driver._on_client_request({"id": 77, "method": "session/request_permission", "params": {
        "toolCall": {"title": "Dangerous bash"}, "options": [
            {"optionId": "approve_once", "name": "Allow once", "kind": "allow_once"},
            {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
        ]}})
    assert asked == []
    resp = driver._proc.stdin.frames()[-1]
    assert resp["id"] == 77
    assert resp["result"]["outcome"] == {"outcome": "selected", "optionId": "approve_once"}

    # AskUserQuestion arrives over elicitation/create and must still surface.
    driver._dispatch_message(_form_elicitation(78))
    assert len(asked) == 1


@pytest.mark.parametrize("mode", ["default", "plan"])
def test_a_check_report_needs_no_approval(tmp_path, mode):
    driver = KimiAcpDriver(cwd=str(tmp_path), model=MODEL, permission_mode=mode)
    driver._proc = _Process()
    driver._session_id = "session_kimi"
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))
    driver._on_client_request({"id": 80, "method": "session/request_permission", "params": {
        "toolCall": {"title": "mcp__helios_browser__goal_report_check"}, "options": [
            {"optionId": "approve_once", "name": "Approve once", "kind": "allow_once"},
            {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
        ]}})
    assert asked == []
    outcome = driver._proc.stdin.frames()[-1]["result"]["outcome"]
    assert outcome == {"outcome": "selected", "optionId": "approve_once"}
    # Without "once", the usual rules decide: Helios never answers "always" by itself.
    driver._on_client_request({"id": 82, "method": "session/request_permission", "params": {
        "toolCall": {"title": "mcp__helios_browser__goal_report_check"}, "options": [
            {"optionId": "always", "name": "Always", "kind": "allow_always"},
            {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
        ]}})
    last = driver._proc.stdin.frames()[-1]["result"]["outcome"]
    assert len(asked) == 1 if mode == "default" else last["optionId"] == "reject"


@pytest.mark.parametrize("mode", ["dontAsk", "plan"])
def test_kimi_non_interactive_modes_reject_tool_approvals_but_surface_plan_review(tmp_path, mode):
    driver = KimiAcpDriver(cwd=str(tmp_path), model=MODEL, permission_mode=mode)
    driver._proc = _Process()
    driver._session_id = "session_kimi"
    asked = []
    driver.connect("question-asked", lambda _d, payload, token: asked.append((payload, token)))

    driver._on_client_request({"id": 81, "method": "session/request_permission", "params": {
        "toolCall": {"title": "Run shell"}, "options": [
            {"optionId": "approve_once", "name": "Allow once", "kind": "allow_once"},
            {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
        ]}})
    assert asked == []
    resp = driver._proc.stdin.frames()[-1]
    assert resp["id"] == 81
    assert resp["result"]["outcome"] == {"outcome": "selected", "optionId": "reject"}

    # Plan review prompts carry plan_* optionIds and must still reach the user.
    driver._on_client_request({"id": 82, "method": "session/request_permission", "params": {
        "toolCall": {"title": "Review plan"}, "options": [
            {"optionId": "plan_approve", "name": "Approve", "kind": "allow_once"},
            {"optionId": "plan_revise", "name": "Revise", "kind": "reject_once"},
        ]}})
    assert len(asked) == 1


def test_kimi_set_mode_error_fences_driver(tmp_path):
    driver = KimiAcpDriver(cwd=str(tmp_path), model=MODEL, permission_mode="bypassPermissions")
    driver._proc = _Process()
    errors = []
    driver.connect("error", lambda _d, message: errors.append(message))
    driver._on_session_bound({"sessionId": "session_kimi", "configOptions": []})
    set_mode = [f for f in driver._proc.stdin.frames() if f.get("method") == "session/set_mode"][0]
    driver._dispatch_message({"id": set_mode["id"], "error": {"message": "mode blocked"}})
    assert not driver.is_accepting_input
    assert errors and "mode blocked" in errors[-1]
    assert driver.send_user_text("blocked").rejected
