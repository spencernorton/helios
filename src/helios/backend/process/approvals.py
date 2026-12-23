"""What an approval dialog says, the same for every provider.

A driver reads its provider's request and sends the answer back in that
provider's protocol. The question, the details and the names of the buttons come
from here, so a button means one thing everywhere. ``widgets/question_dialog.py``
draws the dialog.
"""

from __future__ import annotations

from collections.abc import Iterable
import json
import os
from typing import Any

from helios.backend.sensitive_text import redact_arguments
from helios.backend.tool_diff import EDIT_TOOLS, edit_diff, edit_path
from helios.desktop import on_network

ALLOW_ONCE = "Allow once"
ALLOW_SESSION = "Allow for this session"
DENY = "Deny"

_DETAIL_CHARS = 20_000
_REASON_CHARS = 1_200


def approval_payload(
    agent: str,
    tool: str,
    arguments: dict,
    answers: Iterable[str],
    *,
    cwd: str,
    cwd_label: str = "Working directory",
    action: str = "",
    reason: str = "",
    notes: Iterable[str] = (),
    detail: dict | None = None,
    scope: str = "",
    takes_words: bool = False,
) -> dict:
    """The dialog for one request.

    ``answers`` are the buttons in their order, and one of them is "Deny".
    ``cwd`` is the folder that the provider runs this request in, and
    ``cwd_label`` says so, or names what it is if the provider does not tell.
    ``scope`` says what more than this request an answer allows. ``takes_words``
    adds a line for what the agent should do instead. Its text comes back as the
    answer in place of "Deny", and must never allow anything.
    """
    reason = str(reason or (tool == "Bash" and arguments.get("description")) or "").strip()
    if len(reason) > _REASON_CHARS:
        reason = f"{reason[:_REASON_CHARS]}…"  # the action itself is never cut
    question = f"Allow {agent} to {action or _action(tool, arguments)}?"
    return {
        "presentation": "tool-approval",
        "caption": "\n".join(filter(None, (*notes, *_notes(tool, arguments, cwd, cwd_label)))),
        "detail": detail or approval_detail(tool, arguments),
        "grantScope": scope,
        "feedback": DENY if takes_words else "",
        "feedbackTitle": f"What should {agent} do instead?",
        "questions": [{
            "header": "Tool approval",
            "question": "\n\n".join(filter(None, (question, reason))),
            "options": list(answers),
        }],
    }


def label_choices(choices: Iterable[tuple[str, str, Any]]) -> dict[str, Any]:
    """Button label -> the provider's own choice.

    Each choice comes with the shared label it earns by what it does, if any, and
    with the provider's own name for it. A name that repeats a shared label would
    make a button do something other than what it says, so that choice is left out.
    """
    labels: dict[str, Any] = {}
    for shared, name, choice in choices:
        label = shared
        if not shared or shared in labels:
            label = name
            if name in {"", ALLOW_ONCE, ALLOW_SESSION, DENY} or name in labels:
                continue
        labels[label] = choice
    return labels


def approval_detail(tool: str, arguments: dict) -> dict | None:
    """The action in full: a command, a diff, a file's new content, or the arguments."""
    command = arguments.get("command")
    if tool == "Bash" and isinstance(command, str):
        # Neither cut nor masked: a hidden part would be approved unseen.
        return {"kind": "code", "title": "Command", "text": command}
    if tool in EDIT_TOOLS:
        path = edit_path(arguments)
        diff = edit_diff(tool, arguments, _DETAIL_CHARS)
        if diff:
            return {"kind": "diff", "title": path, "text": diff}
        text = next((value for key in ("content", "new_string", "new_source")
                     if isinstance(value := arguments.get(key), str) and value), "")
        if text:
            left_out = len(text) - _DETAIL_CHARS
            note = f"\n… {left_out:,} more characters not shown" if left_out > 0 else ""
            return {"kind": "code", "title": path, "text": text[:_DETAIL_CHARS] + note}
    if not arguments:
        return None
    return {"kind": "code", "title": "Arguments", "text": json.dumps(
        redact_arguments(arguments), ensure_ascii=False, indent=2, default=str)}


def _action(tool: str, arguments: dict) -> str:
    if tool == "Bash":
        return "run this command"
    path = edit_path(arguments)
    if path and (tool == "Read" or tool in EDIT_TOOLS):
        verb = tool.lower() if tool in {"Read", "Write"} else "edit"
        return f"{verb} {os.path.basename(path)}"
    server, _, remote_tool = tool.removeprefix("mcp__").partition("__")
    if tool.startswith("mcp__") and remote_tool:
        return f"use {remote_tool} from {server}"
    return f"use {tool or 'this tool'}"


def _notes(tool: str, arguments: dict, cwd: str, cwd_label: str) -> list[str]:
    """What the command or the diff does not show."""
    if tool.startswith("mcp__"):
        return []  # its server may run anywhere, and its arguments mean what it says
    path = edit_path(arguments)
    overwrites = arguments.get("mode") != "append"
    return [note for note, applies in (
        (f"{cwd_label}: {cwd}",
         arguments and tool == "Bash" or path and not os.path.isabs(path)),
        ("Runs in the background.", arguments.get("run_in_background")),
        ("Runs outside the sandbox.", arguments.get("dangerouslyDisableSandbox")),
        ("Changes every match in the file.", tool == "Edit" and arguments.get("replace_all")),
        ("Replaces the existing file." if overwrites else "Adds to the end of the existing file.",
         tool == "Write" and path and not on_network(path) and os.path.isfile(os.path.join(cwd, path))),
    ) if applies]
