"""Pure builders for the Codex App Server v2 contract.

Keeping protocol policy outside the GObject driver makes permission and
interaction behavior directly testable in Helios's slim CI environment.
"""

from __future__ import annotations

import copy
import os
from typing import Any

from helios.backend import browser_tools
from helios.backend.process.approvals import ALLOW_ONCE, ALLOW_SESSION, DENY, approval_payload
from helios.backend.process.codex_events import change_kind, strip_shell_wrapper
from helios.backend.codex_context import CODEX_DEVELOPER_INSTRUCTIONS
from helios.backend.project_perms import (
    AUTONOMY_MODE,
    canonical_cwd,
    codex_permission_profile,
    effective_execution_mode,
)
from helios.backend.rate_limits import humanize_window_mins, measured_percent
from helios.backend.workflow_modes import (
    PLAN_WORKFLOW_MODE,
    canonical_workflow_mode,
)


APPROVAL_METHODS = {
    "item/commandExecution/requestApproval",
    "item/fileChange/requestApproval",
}
USER_INPUT_METHOD = "item/tool/requestUserInput"
PERMISSIONS_METHOD = "item/permissions/requestApproval"
MCP_ELICITATION_METHOD = "mcpServer/elicitation/request"
#: What opens the shared approval dialog.
ASKS_APPROVAL = APPROVAL_METHODS | {PERMISSIONS_METHOD, MCP_ELICITATION_METHOD}
DYNAMIC_TOOL_METHOD = "item/tool/call"

_ALLOW_TURN = "Allow for this turn"
_DECISIONS = {
    ALLOW_ONCE: "accept",
    ALLOW_SESSION: "acceptForSession",
    DENY: "decline",
}
# A folder that Codex names by what it is.
_SPECIAL_FOLDERS = {
    "root": "the whole file system",
    "minimal": "basic system files",
    "project_roots": "the project folder",
    "tmpdir": "the temporary folder",
    "slash_tmp": "/tmp",
}


def _thread_config(cwd: str = "", browser_scope: object | None = None) -> dict[str, Any]:
    """Return Helios's fail-closed Codex thread feature policy."""

    config = {
        # Helios opts into and tests the experimental request-input/tool
        # contract itself. Suppress only Codex's generic startup banner;
        # typed runtime, configuration, and Guardian warnings still flow
        # through the provider-notice signal.
        "suppress_unstable_features_warning": True,
        "features": {"default_mode_request_user_input": True},
        # Native task planning is an opt-in Codex tool. Without this flag
        # ordinary GPT turns never emit turn/plan/updated.
        "tools": {"update_plan": {"enabled": True}},
        # Standard Helios Work is single-agent. A later explicit Parallel
        # lease can replace this only with family budgets and supervision.
        "agents": {"enabled": False},
    }
    # Codex starts each thread's MCP servers from its own config layer, so the
    # browser pane's tools ride on the thread rather than ~/.codex/config.toml.
    browser = browser_tools.server_entry(cwd, "GPT", scope=browser_scope)
    if browser is not None:
        # Pre-approved: the pane itself asks before an agent reads a non-local site.
        # The person may take a while to answer the pane's own consent dialog.
        config["mcp_servers"] = {browser_tools.MCP_SERVER_NAME: {
            **browser, "default_tools_approval_mode": "approve", "tool_timeout_sec": 180}}
    return config


def build_thread_params(
    *,
    cwd: str,
    model: str,
    permission_mode: str,
    workflow_mode: str = "default",
    thread_id: str = "",
    browser_scope: object | None = None,
) -> dict[str, Any]:
    """Build schema-exact ``thread/start`` or ``thread/resume`` params."""

    workflow_mode = canonical_workflow_mode(workflow_mode)
    if workflow_mode == PLAN_WORKFLOW_MODE:
        permission_mode = "plan"
    permission_mode = effective_execution_mode(permission_mode, cwd, provider="openai")
    approval, sandbox, reviewer, _network = codex_permission_profile(permission_mode)
    if sandbox == "danger-full-access" and permission_mode != AUTONOMY_MODE:
        raise ValueError("Codex danger-full-access requires explicit Bypass permissions")
    params: dict[str, Any] = {
        "cwd": cwd,
        "model": model or None,
        "approvalPolicy": approval,
        "approvalsReviewer": reviewer,
        "sandbox": sandbox,
        "personality": "pragmatic",
        # App Server keeps request_user_input outside default-mode tools unless
        # this tested feature policy is installed on the native thread.
        "config": _thread_config(cwd, browser_scope),
    }
    if thread_id:
        params["threadId"] = thread_id
        # Helios reads only the resumed thread id; history comes from the
        # native rollout mirror. Full-history hydration on resume is
        # deprecated for paginated threads (Codex 0.172 sends a
        # deprecationNotice on every resume without this, which Helios
        # surfaces as a toast).
        params["excludeTurns"] = True
    else:
        params.update(
            {
                "ephemeral": False,
                "serviceName": "helios",
                "threadSource": "helios",
            }
        )
    return params


def build_turn_start_params(
    *,
    thread_id: str,
    text: str,
    permission_mode: str,
    cwd: str,
    model: str = "",
    effort: str = "",
    workflow_mode: str = "default",
    client_message_id: str = "",
) -> dict[str, Any]:
    workflow_mode = canonical_workflow_mode(workflow_mode)
    if workflow_mode == PLAN_WORKFLOW_MODE:
        permission_mode = "plan"
    permission_mode = effective_execution_mode(permission_mode, cwd, provider="openai")
    approval, sandbox, reviewer, network = codex_permission_profile(permission_mode)
    if sandbox == "danger-full-access" and permission_mode != AUTONOMY_MODE:
        raise ValueError("Codex danger-full-access requires explicit Bypass permissions")
    if sandbox == "danger-full-access":
        sandbox_policy = {"type": "dangerFullAccess"}
    elif sandbox == "read-only":
        sandbox_policy = {"type": "readOnly", "networkAccess": network}
    else:
        root = canonical_cwd(cwd)
        sandbox_policy = {
            "type": "workspaceWrite",
            "writableRoots": [root] if root else [],
            "networkAccess": network,
        }
    params: dict[str, Any] = {
        "threadId": thread_id,
        "input": [{"type": "text", "text": text}],
        # App Server applies these sticky overrides to this turn and later
        # turns. Emitting them every time keeps the current conversation
        # aligned with Helios even after a live toolbar change.
        "approvalPolicy": approval,
        "approvalsReviewer": reviewer,
        "sandboxPolicy": sandbox_policy,
        # Collaboration presets supersede model, effort, and developer
        # instructions. Emit even Default so a sticky Plan preset is cleared.
        # Null developer_instructions deliberately retains Codex's built-in
        # mode instructions; Helios policy travels in typed application
        # context instead of replacing those instructions or contaminating
        # the user's message.
        "collaborationMode": {
            "mode": workflow_mode,
            "settings": {
                "model": model,
                "reasoning_effort": effort or None,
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
    if model:
        params["model"] = model
    if effort:
        params["effort"] = effort
    if client_message_id:
        params["clientUserMessageId"] = client_message_id
    return params


def build_turn_steer_params(
    *,
    thread_id: str,
    turn_id: str,
    text: str,
    client_message_id: str = "",
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "threadId": thread_id,
        "expectedTurnId": turn_id,
        "input": [{"type": "text", "text": text}],
    }
    if client_message_id:
        params["clientUserMessageId"] = client_message_id
    return params


def build_review_settings_params(
    *,
    thread_id: str,
    model: str = "",
    effort: str = "",
) -> dict[str, Any]:
    """Narrow subsequent native work before ``review/start``.

    Review is model work, but it must never mutate the checkout or turn a
    blocked action into an approval prompt. Ordinary ``turn/start`` sends the
    selected Helios profile again, so this sticky narrowing is restored by the
    next explicit non-review turn.
    """

    params: dict[str, Any] = {
        "threadId": thread_id,
        "approvalPolicy": "never",
        "approvalsReviewer": "user",
        "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
    }
    if model:
        params["model"] = model
        # Clear a sticky native Plan preset before entering Review while
        # preserving Codex's built-in Default instructions. Review then owns
        # its own reviewer prompt instead of inheriting a previous workflow.
        params["collaborationMode"] = {
            "mode": "default",
            "settings": {
                "model": model,
                "reasoning_effort": effort or None,
                "developer_instructions": None,
            },
        }
    if effort:
        params["effort"] = effort
    return params


def build_review_start_params(
    *,
    thread_id: str,
    instructions: str = "",
) -> dict[str, Any]:
    """Build one inline native Review request."""

    custom = str(instructions or "").strip()
    target: dict[str, str]
    if custom:
        target = {"type": "custom", "instructions": custom}
    else:
        target = {"type": "uncommittedChanges"}
    return {
        "threadId": thread_id,
        "delivery": "inline",
        "target": target,
    }


def build_thread_fork_params(
    *,
    thread_id: str,
    cwd: str,
    permission_mode: str,
    model: str = "",
    before_turn_id: str = "",
) -> dict[str, Any]:
    """Build a persisted native fork without inherited goal accounting.

    ``deferGoalContinuation`` is deliberately omitted.  On App Server builds
    that support it, setting it true copies the source goal snapshot --
    including consumed tokens and a terminal budget-limited status -- into the
    fork.  A Helios fork owns a new Work and therefore a fresh budget.  The
    user-owned Goal is copied by :class:`WorkCoordinator` and synchronized as
    a new native goal when the forked chat is opened.
    """

    permission_mode = effective_execution_mode(
        permission_mode,
        cwd,
        provider="openai",
    )
    approval, sandbox, reviewer, _network = codex_permission_profile(permission_mode)
    if sandbox == "danger-full-access" and permission_mode != AUTONOMY_MODE:
        raise ValueError("Codex danger-full-access requires explicit Bypass permissions")
    params: dict[str, Any] = {
        "threadId": thread_id,
        "cwd": canonical_cwd(cwd),
        "approvalPolicy": approval,
        "approvalsReviewer": reviewer,
        "sandbox": sandbox,
        "config": _thread_config(cwd),
        "ephemeral": False,
        "threadSource": "helios",
    }
    if model:
        params["model"] = model
    if before_turn_id:
        params["beforeTurnId"] = before_turn_id
    return params


def asks_for_tool(params: dict[str, Any]) -> bool:
    """Whether an MCP elicitation is Codex asking to use a tool, not a server's own form."""
    meta = params.get("_meta")
    return isinstance(meta, dict) and meta.get("codex_approval_kind") == "mcp_tool_call"


def approval_question(
    method: str,
    params: dict[str, Any],
    *,
    cwd: str = "",
    changes: list[dict] | None = None,
    asker: str = "",
) -> dict[str, Any]:
    """Describe a command, file, tool or permission approval in the shared dialog.

    A file approval names only its item. ``changes`` are the files and diffs that
    came with that item. ``asker`` names the sub-agent that asks, if one does.
    """
    cwd = str(params.get("cwd") or cwd)
    answers = list(_DECISIONS)
    tool, arguments, action, detail = "Bash", {}, "", None
    reason = str(params.get("reason") or "")
    notes = [f"Asked by subagent: {asker}." if asker else ""]
    covers = "this exact command in this folder"
    if method == PERMISSIONS_METHOD:
        answers[0] = _ALLOW_TURN
        tool, action, covers = "", "use more permissions", "this access"
        notes.append(f"Working directory: {cwd}" if cwd else "")
        detail = {"kind": "code", "title": "Requested access", "text": "\n".join(
            _permission_profile_details(params.get("permissions"))) or "Not specified"}
    elif method == "item/fileChange/requestApproval":
        tool, covers = "", "later changes to the same files"
        action, detail = _file_changes(changes or [])
        if params.get("grantRoot"):
            notes.append(f"Asks to write anywhere in: {params['grantRoot']}")
    elif method == MCP_ELICITATION_METHOD:
        meta = params["_meta"]
        tool, action = "mcp__", f"use {meta.get('tool_name')} from {params.get('serverName')}"
        arguments = meta["tool_params"] if isinstance(meta.get("tool_params"), dict) else {}
        reason, covers = str(meta.get("tool_description") or ""), "every use of this tool"
        if "session" not in (meta.get("persist") or ()):  # one word or a list of them
            answers.remove(ALLOW_SESSION)
    else:
        command = strip_shell_wrapper(str(params.get("command") or ""))
        arguments = {"command": command} if command else {}
        network = params.get("networkApprovalContext")
        if isinstance(network, dict) and network.get("host"):
            # Codex names neither a command nor a folder when it asks about a host.
            action = f"connect to {network['host']}" + (" for this command" if command else "")
            covers = f"connections to {network['host']}"
        elif params.get("kind") == "writeStdin":
            action = "send input to a running command"
        extra = _permission_profile_details(params.get("additionalPermissions"))
        if extra:
            notes.append("With more permissions than usual:\n" + "\n".join(extra))
    payload = approval_payload(
        "GPT",
        tool,
        arguments,
        answers,
        cwd=cwd,
        action=action,
        reason=reason,
        notes=notes,
        detail=detail,
        scope=(f"“{ALLOW_SESSION}” covers {covers} until this chat's Codex session ends."
               if ALLOW_SESSION in answers else ""),
        # Typed words go to the chat itself, and a sub-agent would not see them.
        takes_words=method != PERMISSIONS_METHOD and not asker,
    )
    payload["suggested"] = answers[0]
    return payload


def _file_changes(changes: list) -> tuple[str, dict]:
    """What a patch does to its files, in short and in full."""
    files = []
    for change in changes:
        if not isinstance(change, dict) or not change.get("path"):
            continue
        kind, path, text = change_kind(change), str(change["path"]), str(change.get("diff") or "")
        moved = change["kind"].get("move_path") if isinstance(change.get("kind"), dict) else ""
        if kind != "update":  # Codex sends the text of a new or deleted file as it is
            text = "\n".join(("-" if kind == "delete" else "+") + line for line in text.splitlines())
        files.append(({"add": "write", "delete": "delete"}.get(kind, "edit"),
                      f"{path} → {moved}" if moved else path, text or "(empty)"))
    if not files:
        return "change files", {
            "kind": "code", "title": "Changes", "text": "Codex did not say which files it would change."}
    if len(files) == 1:
        [(verb, path, text)] = files
        return f"{verb} {os.path.basename(path)}", {"kind": "diff", "title": path, "text": text}
    return f"change {len(files)} files", {"kind": "diff", "title": "", "text": "\n\n".join(
        f"{verb.capitalize()} {path}\n{text}" for verb, path, text in files)}


def typed_instead(method: str, answer: object) -> str:
    """What the user wrote in place of allowing a command, file change or tool.

    An approval has no field for it. Codex's own app ends the turn and lets the
    user write the next message, so these words become that message.
    """
    asked = method in APPROVAL_METHODS or method == MCP_ELICITATION_METHOD
    words = answer.strip() if asked and isinstance(answer, str) else ""
    return "" if words in _DECISIONS else words


def interaction_response(
    method: str,
    answer: object,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the schema-exact response for a supported interaction."""

    if method in APPROVAL_METHODS:
        if typed_instead(method, answer):
            return {"decision": "cancel"}  # declines and ends the turn, so the words come next
        return {"decision": _DECISIONS.get(str(answer or DENY), "decline")}
    if method == MCP_ELICITATION_METHOD:
        if answer not in {ALLOW_ONCE, ALLOW_SESSION}:
            return {"action": "cancel" if typed_instead(method, answer) else "decline"}
        lasts = {"_meta": {"persist": "session"}} if answer == ALLOW_SESSION else {}
        return {"action": "accept", "content": {}, **lasts}
    if method == USER_INPUT_METHOD:
        answers = answer if isinstance(answer, dict) else {}
        return {"answers": answers}
    if method == PERMISSIONS_METHOD:
        requested = (params or {}).get("permissions")
        granted = copy.deepcopy(requested) if isinstance(requested, dict) else {}
        if answer not in {_ALLOW_TURN, ALLOW_SESSION}:
            granted = {}
        return {
            "permissions": granted,
            "scope": "session" if answer == ALLOW_SESSION else "turn",
        }
    raise ValueError(f"unsupported Codex interaction: {method}")


def _permission_profile_details(value: object) -> list[str]:
    """Each requested access on its own line. None is left out: consent covers them all."""
    if not isinstance(value, dict):
        return []
    details: list[str] = []
    network = value.get("network")
    if isinstance(network, dict) and network.get("enabled") is not None:
        details.append(f"Network: {'on' if network['enabled'] else 'off'}")
    file_system = value.get("fileSystem")
    if not isinstance(file_system, dict):
        return details
    for access in ("read", "write"):
        paths = file_system.get(access)
        details += [f"{access.title()}: {path}" for path in paths if path] if isinstance(paths, list) else []
    entries = file_system.get("entries")
    details += [f"{str(entry.get('access') or 'access').title()}: {_permission_path(entry.get('path'))}"
                for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []
    return details


def _permission_path(value: object) -> str:
    if not isinstance(value, dict):
        return str(value or "")
    if value.get("type") == "glob_pattern":
        return f"files that match {value.get('pattern')}"
    special = value.get("value")
    if value.get("type") != "special" or not isinstance(special, dict):
        return str(value.get("path") or value)
    kind, inside = str(special.get("kind") or ""), special.get("subpath")
    folder = _SPECIAL_FOLDERS.get(kind) or f"{kind}: {special.get('path')}"
    return f"{inside} in {folder}" if inside else folder


def rate_limit_rows(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten an App Server rate-limit snapshot for Helios's toolbar."""

    if not isinstance(snapshot, dict):
        return []
    limit_id = str(snapshot.get("limitId") or "codex")
    limit_name = str(snapshot.get("limitName") or "").strip()
    reached = bool(snapshot.get("rateLimitReachedType"))
    rows: list[dict[str, Any]] = []
    for bucket in ("primary", "secondary"):
        window = snapshot.get(bucket)
        if bucket in snapshot and window is None:
            rows.append({"provider": "openai", "rateLimitType": f"{limit_id}_{bucket}", "removed": True})
            continue
        if not isinstance(window, dict):
            continue
        span = humanize_window_mins(window.get("windowDurationMins"))
        # limitName is the backend's own human name for the limit; the span
        # distinguishes the two windows under it. Either alone is still better
        # than the opaque id, and "Codex primary window" is the last resort.
        label = " · ".join(p for p in (limit_name, span) if p)
        rows.append(
            {
                "provider": "openai",
                "rateLimitType": f"{limit_id}_{bucket}",
                "label": label or f"Codex {bucket} window",
                "status": "blocked" if reached else "allowed",
                "usedPercent": measured_percent(window.get("usedPercent")),
                "windowDurationMins": window.get("windowDurationMins"),
                "resetsAt": window.get("resetsAt"),
            }
        )
    return rows
