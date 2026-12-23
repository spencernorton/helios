import os
import shlex

import pytest

from helios.backend.process import codex_app_contract as contract
from helios.backend.process.codex_app_contract import (
    approval_question,
    build_review_settings_params,
    build_review_start_params,
    build_thread_params,
    build_thread_fork_params,
    build_turn_start_params,
    build_turn_steer_params,
    humanize_window_mins,
    interaction_response,
    rate_limit_rows,
    typed_instead,
)
from helios.backend.codex_context import CODEX_DEVELOPER_INSTRUCTIONS
from helios.backend.project_perms import PROTECTED_HOME_CWD


@pytest.mark.parametrize("builder", [build_thread_params, build_turn_start_params])
def test_contract_rejects_unselected_full_access_even_if_profile_regresses(
    builder,
    monkeypatch,
):
    monkeypatch.setattr(
        contract,
        "codex_permission_profile",
        lambda _mode: ("never", "danger-full-access", "user", True),
    )
    kwargs = {
        "cwd": "/repo",
        "model": "gpt-5.6",
        "permission_mode": "default",
    }
    if builder is build_turn_start_params:
        kwargs.update(thread_id="thread-1", text="do it")
    with pytest.raises(ValueError, match="danger-full-access requires explicit Bypass"):
        builder(**kwargs)


def test_thread_params_are_schema_exact_for_start_and_resume():
    start = build_thread_params(cwd="/repo", model="gpt-5.6", permission_mode="auto")
    assert start == {
        "cwd": "/repo",
        "model": "gpt-5.6",
        "approvalPolicy": "on-request",
        "approvalsReviewer": "user",
        "sandbox": "workspace-write",
        "personality": "pragmatic",
        "config": {
            "suppress_unstable_features_warning": True,
            "features": {"default_mode_request_user_input": True},
            "tools": {"update_plan": {"enabled": True}},
            "agents": {"enabled": False},
        },
        "ephemeral": False,
        "serviceName": "helios",
        "threadSource": "helios",
    }
    assert "dynamicTools" not in start
    resume = build_thread_params(
        cwd="/repo",
        model="gpt-5.6",
        permission_mode="default",
        thread_id="thread-1",
    )
    assert resume["threadId"] == "thread-1"
    # Without it Codex 0.172 emits "Full-history hydration is deprecated for
    # paginated threads" on every resume, which Helios toasts.
    assert resume["excludeTurns"] is True
    assert "excludeTurns" not in start
    assert resume["approvalPolicy"] == "on-request"
    assert resume["sandbox"] == "workspace-write"
    assert "ephemeral" not in resume
    assert "dynamicTools" not in resume


def test_turn_start_and_steer_use_v2_text_input():
    assert build_turn_start_params(
        thread_id="th",
        text="hello",
        permission_mode="default",
        cwd="/repo/./src/..",
        model="gpt-5.6",
        effort="high",
    ) == {
        "threadId": "th",
        "input": [{"type": "text", "text": "hello"}],
        "approvalPolicy": "on-request",
        "approvalsReviewer": "user",
        "sandboxPolicy": {
            "type": "workspaceWrite",
            "writableRoots": [os.path.abspath("/repo")],
            "networkAccess": False,
        },
        "model": "gpt-5.6",
        "effort": "high",
        "collaborationMode": {
            "mode": "default",
            "settings": {
                "model": "gpt-5.6",
                "reasoning_effort": "high",
                "developer_instructions": None,
            },
        },
        "additionalContext": {
            "helios-policy": {
                "kind": "application",
                "value": CODEX_DEVELOPER_INSTRUCTIONS,
            }
        },
    }
    assert (
        build_turn_steer_params(
            thread_id="th", turn_id="turn", text="also check tests"
        )["expectedTurnId"]
        == "turn"
    )


def test_native_review_is_inline_and_read_only_before_model_dispatch() -> None:
    assert build_review_settings_params(
        thread_id="thread-1",
        model="gpt-5.6",
        effort="high",
    ) == {
        "threadId": "thread-1",
        "approvalPolicy": "never",
        "approvalsReviewer": "user",
        "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
        "model": "gpt-5.6",
        "effort": "high",
        "collaborationMode": {
            "mode": "default",
            "settings": {
                "model": "gpt-5.6",
                "reasoning_effort": "high",
                "developer_instructions": None,
            },
        },
    }
    assert build_review_start_params(thread_id="thread-1") == {
        "threadId": "thread-1",
        "delivery": "inline",
        "target": {"type": "uncommittedChanges"},
    }
    assert build_review_start_params(
        thread_id="thread-1",
        instructions="  focus on races  ",
    )["target"] == {
        "type": "custom",
        "instructions": "focus on races",
    }


def test_native_fork_is_persisted_fresh_and_never_danger_full_access() -> None:
    params = build_thread_fork_params(
        thread_id="source-thread",
        cwd="/repo/./src/..",
        permission_mode="auto",
        model="gpt-5.6",
        before_turn_id="turn-7",
    )

    assert params == {
        "threadId": "source-thread",
        "cwd": os.path.abspath("/repo"),
        "approvalPolicy": "on-request",
        "approvalsReviewer": "user",
        "sandbox": "workspace-write",
        "config": {
            "suppress_unstable_features_warning": True,
            "features": {"default_mode_request_user_input": True},
            "tools": {"update_plan": {"enabled": True}},
            "agents": {"enabled": False},
        },
        "ephemeral": False,
        "threadSource": "helios",
        "model": "gpt-5.6",
        "beforeTurnId": "turn-7",
    }
    assert "deferGoalContinuation" not in params

    original = contract.codex_permission_profile
    try:
        contract.codex_permission_profile = lambda _mode: (
            "never",
            "danger-full-access",
            "user",
            False,
        )
        with pytest.raises(ValueError, match="danger-full-access requires explicit Bypass"):
            build_thread_fork_params(
                thread_id="source-thread",
                cwd="/repo",
                permission_mode="auto",
            )
    finally:
        contract.codex_permission_profile = original


@pytest.mark.parametrize(
    ("mode", "approval", "reviewer", "sandbox"),
    [
        (
            "bypassPermissions",
            "never",
            "user",
            {"type": "dangerFullAccess"},
        ),
        (
            "plan",
            "never",
            "user",
            {"type": "readOnly", "networkAccess": False},
        ),
        (
            # Auto is one of the two modes that carry egress, so the model can
            # fetch without raising an approval per network command.
            "auto",
            "on-request",
            "user",
            {
                "type": "workspaceWrite",
                "writableRoots": [os.path.abspath("/repo")],
                "networkAccess": True,
            },
        ),
        (
            "default",
            "on-request",
            "user",
            {
                "type": "workspaceWrite",
                "writableRoots": [os.path.abspath("/repo")],
                "networkAccess": False,
            },
        ),
    ],
)
def test_turn_start_carries_current_permission_profile(
    mode, approval, reviewer, sandbox
):
    params = build_turn_start_params(
        thread_id="th",
        text="continue",
        permission_mode=mode,
        cwd="/repo",
    )

    assert params["approvalPolicy"] == approval
    assert params["approvalsReviewer"] == reviewer
    assert params["sandboxPolicy"] == sandbox


def test_home_is_read_only_even_when_caller_requests_auto():
    home = PROTECTED_HOME_CWD

    thread = build_thread_params(
        cwd=home,
        model="gpt-5.6",
        permission_mode="auto",
    )
    turn = build_turn_start_params(
        thread_id="th",
        text="inspect only",
        permission_mode="auto",
        cwd=home,
    )

    assert thread["approvalPolicy"] == "never"
    assert thread["sandbox"] == "read-only"
    assert turn["sandboxPolicy"] == {"type": "readOnly", "networkAccess": False}


def test_native_plan_is_a_workflow_and_forces_read_only_without_replacing_policy():
    params = build_turn_start_params(
        thread_id="th",
        text="inspect and propose a plan",
        permission_mode="auto",
        workflow_mode="plan",
        cwd="/repo",
        model="gpt-5.6",
        effort="high",
    )

    assert params["approvalPolicy"] == "never"
    assert params["sandboxPolicy"] == {
        "type": "readOnly",
        "networkAccess": False,
    }
    assert params["collaborationMode"] == {
        "mode": "plan",
        "settings": {
            "model": "gpt-5.6",
            "reasoning_effort": "high",
            "developer_instructions": None,
        },
    }
    assert params["additionalContext"]["helios-policy"] == {
        "kind": "application",
        "value": CODEX_DEVELOPER_INSTRUCTIONS,
    }


COMMAND = "item/commandExecution/requestApproval"
FILES = "item/fileChange/requestApproval"
TOOL = "mcpServer/elicitation/request"


def test_a_command_approval_shows_the_script_and_folder():
    payload = approval_question(COMMAND, {
        "command": shlex.join(["/bin/bash", "-lc", "touch 'a b' && make test"]),
        "cwd": "/repo", "reason": "May I run the tests?"})
    question = payload["questions"][0]
    assert question["question"] == "Allow GPT to run this command?\n\nMay I run the tests?"
    assert question["options"] == ["Allow once", "Allow for this session", "Deny"]
    assert payload["detail"] == {"kind": "code", "title": "Command", "text": "touch 'a b' && make test"}
    assert payload["caption"] == "Working directory: /repo"
    assert payload["grantScope"] == (
        "“Allow for this session” covers this exact command in this folder until this chat's Codex session ends.")


def test_a_command_approval_names_the_host_and_every_extra_permission():
    payload = approval_question(COMMAND, {
        "command": "curl https://example.test", "cwd": "/repo",
        "networkApprovalContext": {"host": "example.test", "protocol": "https"},
        "additionalPermissions": {"fileSystem": {"entries": [
            {"access": "write", "path": {"type": "path", "path": f"/outside/{index}"}} for index in range(30)]}}})
    assert payload["questions"][0]["question"] == "Allow GPT to connect to example.test for this command?"
    assert "connections to example.test" in payload["grantScope"]
    assert "Write: /outside/0\n" in payload["caption"] and "Write: /outside/29\n" in payload["caption"]


def test_a_network_approval_without_a_command_invents_neither_command_nor_folder():
    payload = approval_question(COMMAND, {
        "itemId": "network#https#example.test#443", "command": None, "cwd": None,
        "networkApprovalContext": {"host": "example.test", "protocol": "https"}}, cwd="/repo")
    assert payload["questions"][0]["question"] == "Allow GPT to connect to example.test?"
    assert payload["caption"] == "" and payload["detail"] is None


def test_a_file_approval_shows_every_file_and_its_change():
    new = {"path": "/repo/notes.txt", "kind": {"type": "add"}, "diff": "hello\n"}
    payload = approval_question(FILES, {"itemId": "patch"}, changes=[new])
    assert payload["questions"][0]["question"] == "Allow GPT to write notes.txt?"
    assert payload["detail"] == {"kind": "diff", "title": "/repo/notes.txt", "text": "+hello"}

    payload = approval_question(FILES, {"itemId": "patch", "grantRoot": "/repo"}, changes=[
        new,
        {"path": "/repo/old.sql", "kind": {"type": "delete"}, "diff": "-- a table\n"},
        {"path": "/repo/a.py", "kind": {"type": "update", "move_path": "/repo/b.py"}, "diff": "@@ -1 +1 @@\n-x\n+y"},
    ])
    assert payload["questions"][0]["question"] == "Allow GPT to change 3 files?"
    assert payload["caption"] == "Asks to write anywhere in: /repo"
    assert payload["detail"]["text"] == (
        "Write /repo/notes.txt\n+hello\n\nDelete /repo/old.sql\n--- a table\n\n"
        "Edit /repo/a.py → /repo/b.py\n@@ -1 +1 @@\n-x\n+y")
    assert "did not say" in approval_question(FILES, {"itemId": "patch"})["detail"]["text"]


def _tool_request(persist):
    return {"serverName": "maple", "mode": "form", "message": 'Allow the maple MCP server to run tool "publish"?',
            "requestedSchema": {"type": "object", "properties": {}},
            "_meta": {"codex_approval_kind": "mcp_tool_call", "persist": persist, "tool_name": "publish",
                      "tool_description": "Publish a release.", "tool_params": {"release": "autumn"}}}


def test_an_mcp_tool_approval_shows_the_tool_and_its_arguments():
    payload = approval_question(TOOL, _tool_request(["session", "always"]))
    assert payload["questions"][0]["question"] == "Allow GPT to use publish from maple?\n\nPublish a release."
    assert payload["questions"][0]["options"] == ["Allow once", "Allow for this session", "Deny"]
    assert payload["detail"]["title"] == "Arguments" and '"release": "autumn"' in payload["detail"]["text"]
    assert "covers every use of this tool" in payload["grantScope"]
    # Nothing is offered that Codex would not take.
    payload = approval_question(TOOL, _tool_request("always"))
    assert payload["questions"][0]["options"] == ["Allow once", "Deny"] and not payload["grantScope"]


def test_an_mcp_tool_approval_names_its_server_and_guesses_no_folder():
    request = {**_tool_request("session"), "serverName": "maple__prod"}
    request["_meta"]["tool_params"] = {"file_path": "report.pdf"}  # a file on the server's side
    payload = approval_question(TOOL, request, cwd="/repo")
    assert payload["questions"][0]["question"].startswith("Allow GPT to use publish from maple__prod?")
    assert not payload["caption"]


@pytest.mark.parametrize(("answer", "response"), [
    ("Allow once", {"action": "accept", "content": {}}),
    ("Allow for this session", {"action": "accept", "content": {}, "_meta": {"persist": "session"}}),
    ("Deny", {"action": "decline"}),
    (None, {"action": "decline"}),
    ("Always allow", {"action": "cancel"}),  # typed words end the turn, and never allow anything
])
def test_an_mcp_tool_approval_is_answered_as_an_elicitation(answer, response):
    assert interaction_response(TOOL, answer) == response


def test_a_subagent_is_named_and_gets_no_words_meant_for_the_chat():
    payload = approval_question(COMMAND, {"command": "ls"}, cwd="/repo", asker="reviewer")
    assert payload["caption"] == "Asked by subagent: reviewer.\nWorking directory: /repo"
    assert not payload["feedback"]
    assert approval_question(COMMAND, {"command": "ls"})["feedback"] == "Deny"


@pytest.mark.parametrize(("answer", "decision", "words"), [
    ("Allow once", "accept", ""), ("Allow for this session", "acceptForSession", ""),
    ("Deny", "decline", ""), (None, "decline", ""), ({"answers": []}, "decline", ""),
    ("Use make instead", "cancel", "Use make instead"), ("Deny: Allow once", "cancel", "Deny: Allow once"),
])
def test_only_an_exact_label_allows(answer, decision, words):
    for method in (COMMAND, FILES):
        assert interaction_response(method, answer) == {"decision": decision}
        assert typed_instead(method, answer) == words


def test_user_input_response_wraps_exact_answer_map():
    answers = {"language": {"answers": ["Python"]}}
    assert interaction_response("item/tool/requestUserInput", answers) == {
        "answers": answers
    }


def test_permission_grant_response_preserves_requested_profile_and_scope():
    requested = {"network": {"enabled": True}}
    assert interaction_response(
        "item/permissions/requestApproval",
        "Allow for this session",
        {"permissions": requested},
    ) == {"permissions": requested, "scope": "session"}
    assert interaction_response(
        "item/permissions/requestApproval",
        "Allow once",
        {"permissions": requested},
    ) == {"permissions": {}, "scope": "turn"}
    assert interaction_response(
        "item/permissions/requestApproval",
        None,
        {"permissions": requested},
    ) == {"permissions": {}, "scope": "turn"}


def test_permission_prompt_discloses_requested_grants():
    payload = approval_question(
        "item/permissions/requestApproval",
        {
            "cwd": "/srv/maple",
            "reason": "Download build metadata",
            "permissions": {
                "network": {"enabled": True},
                "fileSystem": {
                    "entries": [
                        {
                            "access": "write",
                            "path": {"type": "path", "path": "/outside/output"},
                        },
                        {
                            "access": "read",
                            "path": {
                                "type": "special",
                                "value": {"kind": "unknown", "path": "/mounted/data"},
                            },
                        },
                        {"access": "write", "path": {"type": "special", "value": {"kind": "root"}}},
                        {"access": "write", "path": {
                            "type": "special", "value": {"kind": "project_roots", "subpath": "build"}}},
                        {"access": "read", "path": {"type": "glob_pattern", "pattern": "**/*.log"}},
                    ]
                },
            },
        },
    )

    question = payload["questions"][0]
    assert question["question"] == "Allow GPT to use more permissions?\n\nDownload build metadata"
    assert payload["caption"] == "Working directory: /srv/maple"
    assert payload["detail"]["text"] == (
        "Network: on\nWrite: /outside/output\nRead: unknown: /mounted/data\n"
        "Write: the whole file system\nWrite: build in the project folder\nRead: files that match **/*.log")
    assert question["options"] == ["Allow for this turn", "Allow for this session", "Deny"]
    assert payload["suggested"] == "Allow for this turn"


def test_rate_limit_snapshot_flattens_without_losing_percent():
    rows = rate_limit_rows(
        {
            "limitId": "codex",
            "primary": {
                "usedPercent": 72,
                "windowDurationMins": 300,
                "resetsAt": 123,
            },
            "secondary": {"usedPercent": 9},
        }
    )
    assert rows[0]["rateLimitType"] == "codex_primary"
    assert rows[0]["usedPercent"] == 72
    assert rows[1]["rateLimitType"] == "codex_secondary"


def test_rate_limit_rows_label_windows_from_duration_not_limit_id():
    """The meter must never render the opaque backend limit id.

    `limitId` is a nullable free-form string in the 0.149.1 schema
    (v2/AccountRateLimitsUpdatedNotification.json), so a label table keyed on
    it shows `codex_primary` the moment OpenAI renames a limit.
    """

    rows = rate_limit_rows(
        {
            "limitId": "gpt-5-codex-max-2026",
            "limitName": "ChatGPT Pro",
            "primary": {"usedPercent": 72, "windowDurationMins": 300},
            "secondary": {"usedPercent": 9, "windowDurationMins": 10080},
        }
    )
    assert rows[0]["label"] == "ChatGPT Pro · 5-hour usage"
    assert rows[1]["label"] == "ChatGPT Pro · Weekly usage"
    # The routing key stays the id — only the rendered label is humanized.
    assert rows[0]["rateLimitType"] == "gpt-5-codex-max-2026_primary"


def test_rate_limit_rows_label_falls_back_when_cli_sends_neither_field():
    rows = rate_limit_rows({"primary": {"usedPercent": 5}})
    assert rows[0]["label"] == "Codex primary window"


def test_humanize_window_mins_covers_the_units_the_schema_allows():
    assert humanize_window_mins(60) == "Hourly usage"
    assert humanize_window_mins(300) == "5-hour usage"
    assert humanize_window_mins(1440) == "Daily usage"
    assert humanize_window_mins(4320) == "3-day usage"
    assert humanize_window_mins(10080) == "Weekly usage"
    assert humanize_window_mins(20160) == "2-week usage"
    assert humanize_window_mins(15) == "15-minute usage"
    assert humanize_window_mins(None) == ""
    assert humanize_window_mins(0) == ""
    assert humanize_window_mins("nonsense") == ""


@pytest.mark.parametrize("thread_id", ["", "existing-thread"])
def test_bypass_start_and_resume_preserve_execution_controls(thread_id):
    params = build_thread_params(
        cwd="/repo", model="gpt-6-astra", permission_mode="bypassPermissions",
        thread_id=thread_id,
    )
    assert params["sandbox"] == "danger-full-access"
    assert params["approvalPolicy"] == "never"
    assert params["config"]["agents"] == {"enabled": False}
    assert params["config"]["tools"]["update_plan"]["enabled"] is True


def test_bypass_fork_uses_selected_permissions():
    params = build_thread_fork_params(
        thread_id="source-thread", cwd="/repo", permission_mode="bypassPermissions",
    )
    assert params["sandbox"] == "danger-full-access"
    assert params["approvalPolicy"] == "never"
    assert params["config"]["agents"] == {"enabled": False}


@pytest.mark.parametrize("cwd,workflow", [(PROTECTED_HOME_CWD, "default"), ("/repo", "plan")])
def test_home_and_plan_still_narrow_selected_bypass(cwd, workflow):
    common = dict(cwd=cwd, model="gpt-6-astra", permission_mode="bypassPermissions", workflow_mode=workflow)
    thread = build_thread_params(**common)
    turn = build_turn_start_params(thread_id="thread", text="continue", **common)
    assert thread["sandbox"] == "read-only"
    assert turn["sandboxPolicy"] == {"type": "readOnly", "networkAccess": False}
    assert turn["collaborationMode"]["mode"] == workflow
    assert turn["approvalPolicy"] == "never"
