from __future__ import annotations

import json

import pytest

pytest.importorskip("gi")

from helios.backend.process.streaming import Block  # noqa: E402

from helios.widgets.activity_indicator import (  # noqa: E402
    _state_for_tool,
    STATE_AGENT,
    STATE_ASKING,
    STATE_BASH,
    STATE_EDITING,
    STATE_GENERIC_TOOL,
    STATE_STALLED,
    activity_summary,
    derive_state,
    native_activity_state,
)


def test_native_command_progress_uses_running_state_without_raw_output():
    state, detail = native_activity_state(
        {
            "category": "command",
            "phase": "progress",
            "delta": "secret command output must not be surfaced",
        }
    )

    assert state == STATE_BASH
    assert detail == ""


def test_native_file_and_mcp_activity_have_provider_specific_details():
    assert native_activity_state(
        {
            "category": "file",
            "changes": [{"path": "/repo/src/app.py", "kind": "update"}],
        }
    ) == (STATE_EDITING, ".../src/app.py")
    assert native_activity_state(
        {
            "category": "mcp",
            "server": "github",
            "tool": "search_code",
        }
    ) == (STATE_GENERIC_TOOL, "github · search_code")


def test_native_subagent_progress_reuses_agent_state():
    assert native_activity_state(
        {"category": "subagent", "message": "Reviewing permission flow"}
    ) == (STATE_AGENT, "Reviewing permission flow")


def test_stalled_activity_renders_its_explanation():
    """A provider that has gone quiet says why, instead of a bare tool name."""
    assert native_activity_state(
        {"category": "stalled", "message": "No output from Antigravity for 21+ minutes"}
    ) == (STATE_STALLED, "No output from Antigravity for 21+ minutes")
    assert native_activity_state({"category": "stalled"}) == (STATE_STALLED, "")


def _tool(name, arguments):
    return [Block(type="tool_use", tool_use_name=name, tool_use_input_json=arguments)]


def test_a_tool_may_call_something_else_its_path():
    assert _state_for_tool("mcp__maple__route", {"path": ["a", "b"]})[1] == "maple · route"


@pytest.mark.parametrize("key", ("file_path", "path"))
def test_an_edit_names_its_file_whichever_key_the_provider_uses(key):
    whole = json.dumps({key: "/repo/src/app.py", "old_string": "a"})
    assert derive_state(_tool("Edit", whole)) == (STATE_EDITING, ".../src/app.py")
    # The file is known while the rest of the edit is still being written.
    assert derive_state(_tool("Edit", whole[:-4])) == (STATE_EDITING, ".../src/app.py")


@pytest.mark.parametrize("name", ("AskUserQuestion", "ExitPlanMode"))
def test_a_question_or_plan_review_is_not_shown_as_a_tool_name(name):
    state = derive_state(_tool(name, "{}"))
    assert state == (STATE_ASKING, "") and activity_summary(*state) == "Asking you"
