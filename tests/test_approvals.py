"""What every provider's approval dialog says and offers."""

import pytest

from helios.backend.process.approvals import (
    ALLOW_ONCE,
    ALLOW_SESSION,
    DENY,
    approval_detail,
    approval_payload,
    label_choices,
)


def _payload(tool, arguments, **more):
    return approval_payload("Maple", tool, arguments, (ALLOW_ONCE, DENY), cwd="/srv/maple", **more)


@pytest.mark.parametrize(("tool", "arguments", "action"), [
    ("Bash", {"command": "ls"}, "run this command"),
    ("Read", {"file_path": "/srv/maple/Notes.md"}, "read Notes.md"),
    ("Write", {"file_path": "/srv/maple/Notes.md", "content": "x"}, "write Notes.md"),
    ("Edit", {"file_path": "/srv/maple/a.py", "old_string": "x", "new_string": "y"}, "edit a.py"),
    ("NotebookEdit", {"notebook_path": "/srv/maple/a.ipynb", "new_source": "y"}, "edit a.ipynb"),
    ("mcp__calendar__add_event", {}, "use add_event from calendar"),
    ("WebFetch", {"url": "https://example.test"}, "use WebFetch"),
    ("", {}, "use this tool"),
])
def test_the_question_names_the_action(tool, arguments, action):
    payload = _payload(tool, arguments)
    assert payload["presentation"] == "tool-approval"
    assert payload["questions"][0]["question"] == f"Allow Maple to {action}?"
    assert payload["questions"][0]["options"] == [ALLOW_ONCE, DENY]


def test_the_action_is_shown_whole_and_as_it_is():
    command = "curl -H 'Authorization: Bearer abc' https://example.test\n" + "x" * 30_000 + "\nrm -r build"
    assert approval_detail("Bash", {"command": command}) == {"kind": "code", "title": "Command", "text": command}
    assert approval_detail("Bash", {"command": "ls"})["text"] == "ls"
    edit = approval_detail("Edit", {"file_path": "a.py", "old_string": "x = 1", "new_string": "x = 2"})
    assert edit["kind"] == "diff" and edit["title"] == "a.py" and "+x = 2" in edit["text"]


def test_a_long_file_says_how_much_is_missing():
    long_file = {"file_path": "a.py", "content": "y = 1\n" * 5_000}
    assert approval_detail("Write", long_file)["text"].endswith("more characters not shown")
    # Without the old text there is no diff, only the new content.
    assert approval_detail("Edit", {"file_path": "a.py", "new_string": "z" * 20_500})["text"].endswith(
        "… 500 more characters not shown")


def test_other_tools_show_their_arguments_without_credentials():
    detail = approval_detail("mcp__maple__publish", {"release": "autumn", "token": "fictional"})
    assert detail["title"] == "Arguments" and "autumn" in detail["text"]
    assert "fictional" not in detail["text"]
    assert approval_detail("mcp__maple__publish", {}) is None


def test_the_notes_say_what_the_command_or_diff_does_not_show(tmp_path):
    (tmp_path / "Notes.md").write_text("old")

    def notes(tool, arguments):
        return approval_payload("Maple", tool, arguments, (DENY,), cwd=str(tmp_path))["caption"].splitlines()

    here = f"Working directory: {tmp_path}"
    assert notes("Bash", {"command": "ls", "run_in_background": True}) == [here, "Runs in the background."]
    # The driver knows where a command runs. What the model wrote may be ignored.
    assert notes("Bash", {"command": "ls", "cwd": "/srv", "dangerouslyDisableSandbox": True}) == [
        here, "Runs outside the sandbox."]
    assert notes("Write", {"file_path": "Notes.md", "content": "new"}) == [here, "Replaces the existing file."]
    existing = str(tmp_path / "Notes.md")
    assert notes("Write", {"file_path": existing, "content": "new", "mode": "append"}) == [
        "Adds to the end of the existing file."]
    assert notes("Write", {"file_path": str(tmp_path / "new.md"), "content": "new"}) == []
    assert notes("Edit", {"file_path": existing, "old_string": "a", "new_string": "b", "replace_all": True}) == [
        "Changes every match in the file."]


def test_a_reason_stands_under_the_question_and_never_hides_the_action():
    payload = _payload("Bash", {"command": "make", "description": "Build the site"})
    assert payload["questions"][0]["question"] == "Allow Maple to run this command?\n\nBuild the site"
    payload = _payload("Bash", {"command": "make " + "x" * 5_000}, reason="y" * 5_000)
    assert payload["questions"][0]["question"].endswith("y…")
    assert len(payload["questions"][0]["question"]) < 1_300
    assert len(payload["detail"]["text"]) == 5_005


def test_typed_words_go_with_deny():
    payload = _payload("Bash", {"command": "make"}, takes_words=True)
    assert payload["feedback"] == DENY
    assert payload["feedbackTitle"] == "What should Maple do instead?"
    assert not _payload("Bash", {"command": "make"})["feedback"]


def test_only_what_a_choice_does_earns_it_a_shared_label():
    assert label_choices([
        (ALLOW_ONCE, "Yes", "once"), (ALLOW_SESSION, "Yes, always", "session"), ("", "Always in this project", "saved"),
        (ALLOW_ONCE, "Yes, too", "second"), (DENY, "No", "no"),
    ]) == {ALLOW_ONCE: "once", ALLOW_SESSION: "session", "Always in this project": "saved",
           "Yes, too": "second", DENY: "no"}
    # A name must not make a button do something other than what it says.
    assert label_choices([("", DENY, "saved"), ("", "", "unnamed"), (DENY, "No", "no")]) == {DENY: "no"}
