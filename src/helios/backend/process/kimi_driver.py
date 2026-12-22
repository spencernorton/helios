"""Native Kimi Code subscription sessions over Agent Client Protocol (ACP)."""

from __future__ import annotations

import copy
import json
import os
import re
import signal
import subprocess
import threading
import time
from functools import partial
from typing import Any, NamedTuple

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GObject

from helios.backend import browser_tools, kimi_env, model_catalog
from helios.backend.attachments import kimi_blocks
from helios.backend.kimi_binary import KimiBinaryNotFound, find_kimi_binary
from helios.backend.process.codex_transcript import CodexTranscriptWriter
from helios.backend.process.child_registry import (
    CHILD_GROUP_ENV,
    ChildRegistryPersistenceError,
    ProcessIdentity,
    ProcessTreeTarget,
    abort_unregistered_child,
    is_real_subprocess,
    inspect_process_tree,
    new_group_token,
    reap_process_trees,
    register_child,
    snapshot_group_descendants,
    unregister_if_dead,
    wake_if_stopped,
)
from helios.backend.process.env_scrub import NORVI_TRACKER_ENV, scrubbed_child_env
from helios.backend.process.acknowledged_delivery import JsonRpcDeliveryMixin
from helios.backend.process.cli_driver import _approval_detail
from helios.backend.process.message_queue import (
    ExecutionAcceptanceEvidence, ExecutionDispatchEvidence,
    ExecutionTerminalEvidence, MessageDelivery, PreparedPrompt, RequiredPromptContextError,
)
from helios.backend.process.streaming import Block, StreamingAssistant
from helios.backend.project_perms import (
    PERMISSION_MODES,
    effective_execution_mode,
    execution_mode_restriction_reason,
    is_home_cwd,
)
from helios.backend.sensitive_text import redact_arguments, scrub_sensitive
from helios.backend.transcript import ToolResult, images_in
from helios.log import get_logger

_log = get_logger("kimi-driver")
KIMI_INTERACTIVE_ENV = NORVI_TRACKER_ENV

# Helios permission mode -> Kimi ACP modeId (verified against Kimi Code 2.3.2).
# Kimi's engine names invert the usual convention: ACP "yolo" is Kimi's "Ask When
# Needed" mode (routine edits and commands run automatically while risky commands,
# sensitive files, .git paths, plans, and AskUserQuestion still ask), whereas ACP
# "auto" is AFK mode (skips all guards and denies AskUserQuestion outright).
# Mapping Bypass to "yolo" with driver-side approval of session/request_permission
# eliminates prompts while keeping AskUserQuestion working; Never ask ("dontAsk")
# runs on "default" with driver-side rejection instead of widening to yolo.
_MODES = {
    "default": "default",
    "auto": "yolo",
    "bypassPermissions": "yolo",
    "plan": "plan",
    "dontAsk": "default",
}
_TOOL_NAMES = {
    "read": "Read", "read_text_file": "Read", "write": "Write",
    "write_text_file": "Write", "edit": "Edit", "bash": "Bash",
    "execute": "Bash", "shell": "Bash", "grep": "Grep", "glob": "Glob", "web_search": "WebSearch",
    "web_fetch": "WebFetch", "fetch_url": "WebFetch", "fetchurl": "WebFetch", "agent": "Agent",
    "task": "Agent", "todo": "TodoWrite", "todowrite": "TodoWrite", "todolist": "TodoWrite",
}

# ACP carries narration, notices and answers as the same message chunk. Text this
# short, on one line and followed by a tool call, only introduced that call.
_NARRATION_CHARS = 500
_COMPACTION_STARTED = "Compacting conversation context"
_COMPACTION_CANCELLED = "Compaction cancelled."
_COMPACTION_NOTICES = (_COMPACTION_STARTED, _COMPACTION_CANCELLED, "Compaction is blocked by the current turn")
_COMPACTION_DONE = re.compile(
    r"Compaction completed\.\n- Messages compacted: [\d,]+"
    r"\n- Tokens before: (?P<pre>[\d,]+)\n- Tokens after: (?P<post>[\d,]+)")

# Bookkeeping Kimi puts around a picture, which the transcript already shows.
_MEDIA_WRAPPER = re.compile(
    r'</?(?:image|video)\b[^>]*>\s*\Z|Original attachment saved at: .*\nMIME: "image/', re.S)

_APPROVAL_LABELS = {
    "allow_once": "Allow once", "allow_always": "Allow for this session",
    "reject_once": "Deny", "reject_always": "Deny",
}
# What a session approval covers in Kimi Code 2.3.2: this argument of the call, or
# the whole tool when there is none. Kimi compares them as globs. It skips a leading
# "./", ignores case in paths, and is loose about quotes and backslashes.
_SESSION_GRANTS = {
    "Bash": ("command", "this command in any folder"),
    "Read": ("file_path", "reading this file"), "Write": ("file_path", "writing this file"),
    "Edit": ("file_path", "edits to this file"),
    "Grep": ("pattern", "searches for this pattern in any folder"),
    "Glob": ("pattern", "searches for this pattern in any folder"),
    "WebSearch": ("query", "this search"), "WebFetch": ("url", "this address"),
}
_APPROVAL_PREFIX = "Requesting approval to "
_PLAN_CHOICES = {
    "plan_approve": "Leave plan mode and start the work.",
    "plan_revise": "Stay in plan mode and change the plan.",
    "plan_reject_and_exit": "Drop this plan and leave plan mode.",
}


def _normalize_tool(name: str, args: Any) -> tuple[str, dict]:
    key = name.lower().replace("-", "_")
    parsed = args if isinstance(args, dict) else {}
    display = _TOOL_NAMES.get(key, name or "Tool")
    if display in {"Read", "Write", "Edit"} and "path" in parsed and "file_path" not in parsed:
        parsed = {"file_path" if key == "path" else key: value for key, value in parsed.items()}
    return display, parsed


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if content.get("type") == "text" or isinstance(content.get("text"), str):
            return str(content.get("text") or "")
        if "content" in content:
            return _content_text(content["content"])
    if isinstance(content, list):
        return "\n".join(filter(None, (_content_text(row) for row in content)))
    return ""


def _frame_tool_name(update: dict, raw_input: dict) -> str:
    """The tool a frame names, or its title when only prose is available.

    The frame that opens a call is titled with the tool's own name. Later frames
    retitle it for people ("Running: ..."), and ACP's ``kind`` groups every tool
    it does not know under "other".
    """
    title = str(update.get("title") or "")
    if title and update.get("status") == "pending":
        return title
    kind = str(update.get("kind") or "")
    if kind == "fetch":
        return "WebSearch" if raw_input.get("query") or title == "WebSearch" else "WebFetch"
    return kind if kind not in {"", "other"} else title


def _row_text(row: dict) -> str:
    """A row of tool output: its text, or the address of media Helios does not fetch."""
    if row.get("type") == "text":
        text = _content_text(row)
        return "" if _MEDIA_WRAPPER.match(text) else text
    link = next((str(part.get("url") or "") for part in row.values() if isinstance(part, dict)), "")
    return link if link.startswith(("https://", "http://")) else ""


def _tool_output(update: dict, name: str) -> str:
    """Readable text of a finished call. Kimi stringifies structured output."""
    raw = update.get("rawOutput")
    if isinstance(raw, list) and raw:
        return "\n".join(text for row in raw if isinstance(row, dict) and (text := _row_text(row)))
    text = _content_text(update.get("content"))
    if name == "AskUserQuestion":
        try:
            answers = json.loads(text).get("answers")
        except (ValueError, AttributeError):
            return text
        if isinstance(answers, dict) and answers:
            return "\n".join(f"{question}\n    {answer}" for question, answer in answers.items())
    return text


def _session_scope(tool: str, arguments: dict) -> str:
    key, scope = _SESSION_GRANTS.get(tool, ("", ""))
    # A sub-agent's request has no arguments. Only its command and path cannot be empty.
    if not arguments.get(key) and (arguments or key not in {"command", "file_path"}):
        return "this tool, with any arguments"
    if key == "file_path":
        return f"{scope}, and about close variants of its path, such as other capital letters or quotes"
    return f"{scope}, and about close variants, such as a leading ./ or other quotes"


def _form_question_payload(params: dict, asked: Any = None) -> dict | None:
    """Translate the Kimi ACP bridge's qN schema fields into question rows.

    The form joins its questions line by line. ``asked``, from the arguments of
    the call, keeps them apart when one of them has several lines.
    """
    schema = params.get("requestedSchema")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, dict) or not properties:
        return None

    message = str(params.get("message") or "")
    lines = [str(row.get("question")) for row in asked if isinstance(row, dict)] if isinstance(asked, list) else []
    if "\n".join(lines) != message:
        lines = message.splitlines()
    aligned = len(lines) == len(properties)
    rows = []
    for index, (key, field) in enumerate(properties.items()):
        if not isinstance(field, dict):
            return {"questions": []}
        multi = field.get("type") == "array"
        choices = field.get("items") if multi else field
        variants = choices.get("anyOf" if multi else "oneOf") if isinstance(choices, dict) else None
        # The dialog trims labels, so two that differ only in spaces are one choice.
        options = {
            variant["const"].strip(): {"label": variant["const"], "description": variant.get("description") or ""}
            for variant in variants
            if isinstance(variant, dict) and isinstance(variant.get("const"), str)
        } if isinstance(variants, list) else {}
        prompt = lines[index] if aligned else ""
        description = str(field.get("description") or "")
        rows.append({
            "id": key,
            "header": str(field.get("title") or f"Question {index + 1}"),
            "prompt": prompt,
            "question": "\n\n".join(dict.fromkeys(filter(None, (prompt, description)))),
            "multiSelect": multi,
            "allowOther": True,
            "options": list(options.values()),
        })
    return {
        "questions": rows,
        # Without those arguments a question of several lines is ambiguous. Keep
        # the text available as context without assigning it to the wrong field.
        "caption": "" if aligned else message,
    }


def _form_answers(payload: dict, answer: Any) -> dict[str, list[str]] | None:
    """Chosen or typed values under their field IDs, or None if one is missing."""
    if not isinstance(answer, dict) or not payload["questions"]:
        return None
    answers = {}
    for row in payload["questions"]:
        entry = answer.get(row["id"])
        values = entry.get("answers") if isinstance(entry, dict) else None
        if not isinstance(values, list) or not values or any(
                not isinstance(value, str) or not value.strip() for value in values):
            return None
        # Kimi only takes its own exact value back.
        offered = {option["label"].strip(): option["label"] for option in row["options"]}
        answers[row["id"]] = [offered.get(value, value) for value in values]
    return answers


def _is_listed(row: dict, values: list[str]) -> bool:
    """Kimi drops a form value it did not offer. A field without choices takes any text."""
    labels = {option["label"] for option in row["options"]}
    return not labels or labels.issuperset(values)


def _read_permission(params: dict) -> tuple[dict, list[dict], str]:
    """A permission request's tool, its usable options, and what it really asks."""
    tool = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
    # The dialog trims every label and answers with it, so trim them here too.
    options = [{**row, "name": str(row.get("name") or "").strip() or row["optionId"]}
               for row in params.get("options") or []
               if isinstance(row, dict) and isinstance(row.get("optionId"), str) and row["optionId"].strip()]
    refusals = [row for row in options if str(row.get("kind")).startswith("reject")]
    if tool.get("title") == "AskUserQuestion":
        # Kimi's fallback when it cannot use a form. Its Skip row is our Cancel.
        kind, options = "question", [row for row in options if row not in refusals]
    elif any(row["optionId"].startswith("plan_") for row in options):
        kind = "plan"
    else:
        return tool, options, "tool"
    # The model names these. A name can only mean one choice, and "Revise" is never an approach.
    owner = {row["name"]: row for row in [*options, *refusals]}
    return tool, [row for row in options if owner[row["name"]] is row], kind


def _approval_choices(options: list[dict]) -> dict[str, str]:
    """Button label -> native option ID. There is always a Deny.

    Only an option's kind can earn it a fixed label. A name that repeats one
    would make a button do something other than what it says.
    """
    fixed = set(_APPROVAL_LABELS.values())
    choices: dict[str, str] = {}
    for row in options:
        label = _APPROVAL_LABELS.get(str(row.get("kind") or ""))
        if label is None or label in choices:
            label = row["name"]
            if label in fixed or label in choices:
                continue
        choices[label] = row["optionId"]
    choices.setdefault("Deny", "")
    return choices


def _permission_question(tool: dict, options: list[dict]) -> dict:
    return {"questions": [{
        "question": _content_text(tool.get("content")) or "Kimi requested input",
        "header": "Question", "multiSelect": False, "allowOther": True,
        "options": [{"label": row["name"]} for row in options]}]}


def _permission_answer(params: dict, answer: Any) -> tuple[str, str]:
    """The native option for an answer, plus any text its options cannot carry."""
    tool, options, kind = _read_permission(params)
    text = answer.strip() if isinstance(answer, str) else ""
    if kind == "tool":
        choices = _approval_choices(options)
        return choices.get(text, choices["Deny"]), ""
    chosen = next((row["optionId"] for row in options if row["name"] == text), "")
    if chosen or not text:
        return chosen, ""
    if kind == "plan":
        return "", f"Please change the plan:\n\n{text}"
    return "", _own_words_message([(_permission_question(tool, options)["questions"][0], [text])])


def _own_words_message(answers: list[tuple[dict, list[str]]], context: str = "") -> str:
    """The follow-up that carries an answer Kimi's form has no field for.

    It quotes Kimi's question and choices. A ``@/path`` in a message attaches that
    file, whoever sends the message and whenever, and only the user may ask for it.
    A space after the ``@`` keeps what Kimi wrote from doing so.
    """
    def quote(kimi: str) -> str:
        return re.sub(r'@(?=[/~"])', "@ ", kimi)

    lines = ["Here is my answer:\n" if len(answers) == 1 else "Here are my answers:\n"]
    if context:
        lines.append(f"{quote(context)}\n")
    for row, values in answers:
        offered = {option["label"] for option in row["options"]}
        question = " ".join((row.get("prompt") or row["question"] or row["header"]).split())
        answer = ", ".join(quote(value) if value in offered else value for value in values)
        lines.append(f"- **{quote(question)}** {answer}")
    return "\n".join(lines)


class KimiDriverSpawnError(RuntimeError):
    pass


def _acp_stdio_server(name: str, command: str, args: list[str]) -> dict[str, Any]:
    """One ACP stdio server. ``env`` is a required list of name/value pairs:
    Kimi skips an entry without it, or with an object, and reports no error."""
    return {"name": name, "command": command, "args": list(args), "env": []}


class _Asked(NamedTuple):
    """A request that is open in front of the user."""

    request: dict
    turn: str  # that asked. Empty for a sub-agent and for a turn that Kimi started by itself.
    background: bool  # the turn goes on without the answer
    form: dict | None


class KimiAcpDriver(JsonRpcDeliveryMixin, GObject.Object):
    display_name = "kimi"
    provider = "kimi"

    __gsignals__ = {
        "session-started": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),
        "assistant-streaming": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "turn-appended": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "result": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "usage-updated": (GObject.SignalFlags.RUN_FIRST, None, (int, int)),
        "rate-limit-updated": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "budget-exhausted": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "question-asked": (GObject.SignalFlags.RUN_FIRST, None, (object, str)),
        "interaction-resolved": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "queued-user-sent": (GObject.SignalFlags.RUN_FIRST, None, (int, str)),
        "delivery-confirmed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "error": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "exited": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
        "spend-updated": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "agents-updated": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "context-compacted": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "capabilities-updated": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "activity-updated": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "plan-updated": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "turn-status-updated": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "thread-forked": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "permission-mode-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "reply-queued": (GObject.SignalFlags.RUN_FIRST, None, (int, str)),
    }

    def __init__(self, cwd: str, model: str = "", permission_mode: str = "default",
                 resume_session_id: str | None = None, effort: str = "",
                 **kwargs: Any) -> None:
        GObject.Object.__init__(self)
        self._init_user_queue()
        self._cwd = cwd
        self._model = model_catalog.canonical_model_id(model)
        self._model_change_fenced_reason = ""
        self._permission_change_fenced_reason = ""
        self._effort = effort
        self._permission_mode = effective_execution_mode(permission_mode, cwd, provider=self.provider)
        self._resume_session_id = resume_session_id or ""
        self._proc: subprocess.Popen[bytes] | None = None
        self._child_identity: ProcessIdentity | None = None
        self._child_group_token: str | None = None
        self._delegation_env: dict[str, str] = {}
        self._session_id = ""
        self._is_busy = False
        self._accepting_input = False
        self._stopped = False
        self._last_activity = time.monotonic()
        self._streaming: StreamingAssistant | None = None
        self._pending_text = ""
        self._prepared_prompt = None
        self._accepted = False
        self._accepted_turn_id = ""
        self._accounting_failed = False
        self._stderr = ""
        self._startup_pending_text: str | None = None
        self._startup_mode_pending = False
        self._flush_deferred = False
        self._rpc_seq = 0
        self._pending_rpc: dict[int, str] = {}
        self._root_turn_id = ""
        self._turn_usage: dict[str, int] = {}
        self._reported_context_window: tuple[str, int] = ("", 0)
        self._blocks: dict[str, Block] = {}
        self._tool_args: dict[str, str] = {}
        self._tool_outputs: dict[str, str] = {}
        self._compacts_by_itself = False
        self._tool_images: dict[str, list] = {}
        self._failed_tools: set[str] = set()
        self._agents: dict[str, dict[str, str]] = {}
        self._pending_requests: dict[str, _Asked] = {}  # by dialog token
        self._dialogs_shown = 0
        self._stopped_for_reply = False
        self._setting_changes: dict[int, tuple[str, str, Any]] = {}
        self._prompt_rpc_id: int | None = None
        self._config_options: list[dict] = []
        self._transcript = CodexTranscriptWriter(cwd, provider=model_catalog.PROVIDER_KIMI)
        self.init_tools: list[str] = []
        self.init_mcp_servers: list[dict[str, Any]] = []
        self._mcp_servers: list[dict[str, Any]] = []

    @property
    def observed_agent_root_turn_id(self) -> str:
        return self._root_turn_id

    @property
    def has_background_work(self) -> bool:
        """The turn finished, but Kimi still waits for an answer. Never idle-reap it."""
        return bool(self._pending_requests) and not self._is_busy and self.is_running and not self._stopped

    def observed_agent_snapshot(self) -> dict:
        return copy.deepcopy(self._agents)

    def _respond_error(self, request_id: Any, code: int, message: str) -> bool:
        return self._write({"jsonrpc": "2.0", "id": request_id,
                            "error": {"code": code, "message": message}})

    @staticmethod
    def _notify(callback, success: bool, detail: str = "") -> None:
        if callback is not None:
            try:
                callback(success, detail)
            except Exception:
                _log.exception("execution-setting callback failed")

    def _set_config(
        self,
        config_id: str,
        value: str,
        callback=None,
        *,
        applied_value: str | None = None,
    ) -> bool:
        if not value or self._is_busy or not self.is_accepting_input:
            self._notify(callback, False, "the Kimi session is busy or not ready")
            return False
        if not (self._leave_plan_mode_first(value) and self._send("session/set_config_option", {
                "sessionId": self._session_id, "configId": config_id, "value": value})):
            self._notify(callback, False, "Kimi is not accepting input")
            return False
        stored = applied_value if applied_value is not None else value
        self._setting_changes[self._rpc_seq] = (config_id, stored, callback)
        return True

    def set_effort(self, key: str, callback=None) -> bool:
        return self._set_config("thinking", key, callback)

    @property
    def permission_change_pending(self) -> bool:
        return any(cfg == "mode" for cfg, _val, _cb in self._setting_changes.values())

    def set_permission_mode(self, mode: str, callback=None) -> bool:
        if mode not in PERMISSION_MODES:
            self._notify(callback, False, "unknown permission mode")
            return False
        restriction = execution_mode_restriction_reason(
            mode, self._cwd, provider=self.provider)
        if restriction:
            self._notify(callback, False, restriction)
            return False
        native = _MODES.get(mode)
        if native is None:
            self._notify(callback, False, "unknown permission mode")
            return False
        if self.permission_change_pending:
            self._notify(callback, False, "another permission change is pending")
            return False
        if mode == self._permission_mode and not self._permission_change_fenced_reason:
            self._notify(callback, True)
            return True
        return self._set_config("mode", native, callback, applied_value=mode)

    def _leave_plan_mode_first(self, native: str) -> bool:
        """Kimi refuses to enter plan mode twice, and never reports being in it.

        A resumed chat can still be planning, and Kimi can start to plan by
        itself. Its default mode ends that plan and any wider permission level.
        """
        return native != "plan" or self._send(
            "session/set_mode", {"sessionId": self._session_id, "modeId": "default"})

    def _plan_mode_ended(self) -> None:
        """Follow Kimi out of plan mode, which it leaves without saying so.

        Still in "plan", the driver would decline every edit of the approved plan.
        """
        mode = effective_execution_mode("default", self._cwd, provider=self.provider)
        if self._permission_mode == "plan" and mode != "plan":
            self._permission_mode = mode
            self.emit("permission-mode-changed", mode)

    @property
    def model_change_pending(self) -> bool:
        return any(cfg == "model" for cfg, _val, _cb in self._setting_changes.values())

    def set_model(self, model: str, callback=None, *, force: bool = False) -> bool:
        model = model_catalog.canonical_model_id(model) if isinstance(model, str) else ""
        if not model or not model.startswith("kimi-code/"):
            self._notify(callback, False, "unknown Kimi model")
            return False
        if self.model_change_pending:
            self._notify(callback, False, "another model change is pending")
            return False
        if not force and not self._model_change_fenced_reason and model == self._model:
            self._notify(callback, True)
            return True
        return self._set_config("model", model, callback)

    @property
    def supports_manual_compaction(self) -> bool:
        return True

    @property
    def supports_native_fork(self) -> bool:
        return True

    def request_fork(self) -> MessageDelivery:
        if self._is_busy or not self.is_accepting_input or not self._session_id:
            return MessageDelivery("rejected")
        if not self._send("session/fork", {
                "sessionId": self._session_id, "cwd": self._cwd,
                "mcpServers": self._mcp_servers}):
            return MessageDelivery("uncertain")
        return MessageDelivery("pending")

    def set_delegation_env(self, env: dict[str, str] | None) -> None:
        """Attach scoped delegation environment variables injected after env_scrub."""
        self._delegation_env = dict(env) if env else {}

    def start(self) -> None:
        if not self._model or not self._model.startswith("kimi-code/"):
            raise KimiDriverSpawnError("Choose a discovered Kimi model before starting a session.")
        if is_home_cwd(self._cwd):
            raise KimiDriverSpawnError("Kimi sessions cannot start in your home folder. Choose a project directory.")
        try:
            binary = find_kimi_binary()
        except KimiBinaryNotFound as exc:
            raise KimiDriverSpawnError(str(exc)) from exc
        group_token = new_group_token()
        spawn_env = dict(scrubbed_child_env(keep=KIMI_INTERACTIVE_ENV))
        spawn_env.update(self._delegation_env)
        spawn_env[CHILD_GROUP_ENV] = group_token
        try:
            self._proc = subprocess.Popen(
                [str(binary.path), "acp"], cwd=self._cwd, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=spawn_env, bufsize=0,
                start_new_session=True)
        except OSError as exc:
            raise KimiDriverSpawnError("Could not start `kimi acp`.") from exc
        self._child_group_token = group_token
        is_real_proc = is_real_subprocess(self._proc)
        try:
            self._child_identity = register_child(
                self._proc.pid,
                pgid=self._proc.pid,
                own_group=True,
                provider="kimi",
                group_token=group_token,
                require_live=is_real_proc,
            )
        except ChildRegistryPersistenceError as exc:
            abort_unregistered_child(
                self._proc.pid,
                pgid=self._proc.pid,
                start_ticks=(
                    exc.child_identity.start_ticks
                    if exc.child_identity is not None
                    else None
                ),
                group_token=group_token,
                descendants=exc.descendants,
                poll=self._proc.poll,
            )
            self._proc = None
            raise KimiDriverSpawnError(
                f"Could not record Kimi child process for crash recovery: {exc}"
            ) from exc
        self._stopped = False
        self._accepting_input = False
        threading.Thread(target=self._read_stderr, daemon=True, name="kimi-stderr").start()
        threading.Thread(target=self._read_stdout, daemon=True, name="kimi-stdout").start()
        from helios import __version__ as helios_version

        if not self._send("initialize", {
                "protocolVersion": 1,
                "clientInfo": {"name": kimi_env.CLIENT_NAME, "version": helios_version},
                "clientCapabilities": {"elicitation": {"form": {}}}}):
            self.stop(interrupt=False)
            raise KimiDriverSpawnError("Could not initialize `kimi acp`.")

    def _begin_session(self) -> None:
        browser = browser_tools.server_entry(
            self._cwd, "Kimi", scope=getattr(self, "_helios_browser_scope", None),
        )
        self._mcp_servers = [_acp_stdio_server(browser_tools.MCP_SERVER_NAME, browser["command"], browser["args"])
                             ] if browser else []
        try:
            from helios.backend.estate_config import resolve_selected
            from helios.backend.estate_setup import _resolve_estate_script
            from helios.paths import state_dir
            from pathlib import Path
            import sys

            script = _resolve_estate_script(Path(__file__).resolve().parents[4])
            configs, refused = resolve_selected()
            for name, reason in refused.items():
                _log.warning("estate MCP server %s not forwarded to Kimi: %s", name, reason)
            for config in configs:
                if browser and config.name == browser_tools.MCP_SERVER_NAME:
                    continue  # Kimi keeps the last entry of a name; the built-in browser wins
                self._mcp_servers.append(_acp_stdio_server(config.name, sys.executable, [
                    str(script), "--server", config.name, "--manifest", str(state_dir() / "estate-mcp.json")]))
        except Exception as exc:
            _log.info("estate MCP not forwarded to Kimi: %s", exc)
        params: dict[str, Any] = {"sessionId": self._resume_session_id} if self._resume_session_id else {
            "cwd": self._cwd, "mcpServers": self._mcp_servers}
        if self._resume_session_id:
            params.update({"cwd": self._cwd, "mcpServers": self._mcp_servers})
        self._send("session/resume" if self._resume_session_id else "session/new", params)

    def _on_session_bound(self, session: Any) -> None:
        if self._stopped or self._accounting_failed or not isinstance(session, dict):
            return
        sid = session.get("sessionId") or self._resume_session_id
        if not isinstance(sid, str) or not sid or "/" in sid or "\\" in sid:
            self._protocol_failure("Kimi did not report a valid native session identity.")
            return
        if self._resume_session_id and sid != self._resume_session_id:
            self._protocol_failure("Kimi resumed a different session. The requested Work remains blocked.")
            return
        if self._session_id and sid != self._session_id:
            self._protocol_failure("Kimi changed its native session identity. The Work remains blocked.")
            return
        try:
            self._transcript.bind_thread(sid)
        except Exception:
            self._hold_accounting_failure("Helios could not save the Kimi session identity. The session remains blocked.")
            return
        self._session_id = sid
        self._startup_mode_pending = True  # holds every prompt until the mode below is confirmed
        self._config_options = [dict(row) for row in session.get("configOptions") or [] if isinstance(row, dict)]
        model = kimi_env._option(self._config_options, "model")
        thinking = kimi_env._option(self._config_options, "thought_level")
        requested_model = self._model
        requested_effort = self._effort
        reported_model = str(model.get("currentValue") or "")
        reported_effort = str(thinking.get("currentValue") or "")
        if reported_model:
            self._model = reported_model
        if self._resume_session_id and reported_effort and not requested_effort:
            self._effort = reported_effort
        needs_model_switch = bool(
            requested_model
            and requested_model.startswith("kimi-code/")
            and (
                (reported_model and requested_model != reported_model)
                or (bool(self._resume_session_id) and not reported_model)
            )
        )
        announced_model = requested_model if needs_model_switch else self._model
        self.init_tools = ["Read", "Write", "Edit", "Bash", "Grep", "Glob", "WebSearch", "Agent"]
        self.init_mcp_servers = [{"name": str(row.get("name")), "status": "configured"}
                                 for row in self._mcp_servers]
        self._last_activity = time.monotonic()
        self._accepting_input = True
        self._is_busy = False
        self.emit("session-started", sid, self._cwd, announced_model)
        self.emit("capabilities-updated", {"tools": list(self.init_tools),
                  "mcp_servers": list(self.init_mcp_servers), "config_options": copy.deepcopy(self._config_options)})
        self._is_busy = False  # a prompt submitted just now waits, so settings can still change
        if not self._resume_session_id:
            if requested_effort and requested_effort != reported_effort:
                self.set_effort(requested_effort)
        # Reconcile permission mode on both fresh and resumed sessions: Kimi ACP
        # does not hydrate mode into AcpSession on resume, and the user may have
        # changed permissions while the session was idle or evicted.
        native_mode = _MODES.get(self._permission_mode, "default")
        if not (self._leave_plan_mode_first(native_mode)
                and self._send("session/set_mode", {"sessionId": sid, "modeId": native_mode})):
            self._startup_mode_pending = False
            self._protocol_failure("Could not apply the Kimi permission mode.")
            return
        def _fence_startup_model_refusal(detail: str) -> None:
            sfx = f": {detail}" if detail else "."
            msg = f"Kimi refused model {requested_model}{sfx}"
            self._helios_requested_model = self._model
            self._model_change_fenced_reason = msg
            self.end_input()
            self.emit("error", msg)

        if needs_model_switch:
            def _after_startup_model(ok: bool, detail: str) -> None:
                if self._stopped or self._accounting_failed:
                    return
                if ok:
                    self._deliver_startup_prompt()
                else:
                    _fence_startup_model_refusal(detail)

            self.set_model(requested_model, _after_startup_model, force=not bool(reported_model))
        self._is_busy = self._startup_pending_text is not None

    def _deliver_startup_prompt(self) -> None:
        """Send the first prompt once Kimi has confirmed its mode and model.

        The prompt stays in ``_startup_pending_text`` until then, so Stop, an
        exit or a refused setting returns it to the composer. A queued message
        follows that prompt, which may still be on its way, or goes out now if
        a turn has ended meanwhile.
        """
        if self._startup_mode_pending or self.model_change_pending:
            return
        pending, self._startup_pending_text = self._startup_pending_text, None
        if pending is not None:
            self._is_busy = False
            self.send_user_text(pending, _reuse_execution_attempt=True)
        elif self._flush_deferred and not self._is_busy:
            self._flush_user_queue()

    def _flush_user_queue(self) -> None:
        self._flush_deferred = self._startup_mode_pending  # _deliver_startup_prompt() comes back to it
        if not self._flush_deferred:
            super()._flush_user_queue()

    def send_user_text(self, text: str, *, with_context: bool = True,
                       _reuse_execution_attempt: bool = False) -> MessageDelivery:
        refuse = partial(self._refuse, reserved=_reuse_execution_attempt)
        if not self.is_running or self._stopped:
            return refuse("Kimi process is not running. Sign in with `kimi login`.")
        if self._accounting_failed:
            return refuse("Helios could not verify Kimi accounting. New Work remains blocked.")
        if getattr(self, "_model_change_fenced_reason", ""):
            return refuse(self._model_change_fenced_reason)
        if getattr(self, "_permission_change_fenced_reason", ""):
            return refuse(self._permission_change_fenced_reason)
        if self.model_change_pending:
            return refuse("Kimi is still applying the selected model.")
        if self.permission_change_pending:
            return refuse("Kimi is still applying the selected permissions.")
        if self.is_busy and (self._startup_pending_text is None or self._session_id):
            return refuse("Kimi is still processing the current turn.")
        if not self._session_id or self._startup_mode_pending:
            if self._startup_pending_text is not None or not with_context:
                return refuse("Kimi is still preparing this session.")
            reason = self._execution_block_reason()
            if reason:
                return refuse(reason)
            try:
                self._prepare_prompt_context(text)
            except RequiredPromptContextError as exc:
                return refuse(exc.user_message)
            admission_error = self._begin_execution_attempt(reuse_existing=_reuse_execution_attempt)
            if admission_error:
                return refuse(admission_error)
            self._startup_pending_text = text
            self._is_busy = True
            self._last_activity = time.monotonic()
            return MessageDelivery("pending")
        reason = self._execution_block_reason()
        if reason:
            return refuse(reason)
        try:
            prepared = self._prepare_prompt_context(text) if with_context else PreparedPrompt(text)
        except RequiredPromptContextError as exc:
            return refuse(exc.user_message)
        reason = self._begin_execution_attempt(reuse_existing=_reuse_execution_attempt)
        if reason:
            return refuse(reason)
        if not self._record_execution_dispatch(ExecutionDispatchEvidence(
                wire_prompt_text=prepared.text, provider_request_key=self.execution_attempt_id,
                native_binding_id=self._session_id,
                pending_capsule=(
                    prepared.pending_capsule.to_record()
                    if prepared.pending_capsule is not None
                    else None
                ))):
            return self._refuse(
                "Helios could not persist the Kimi dispatch. The message was not sent.", reserved=True)
        self._is_busy = True
        self._accepted = False
        self._accepted_turn_id = ""
        self._root_turn_id = ""
        self._pending_text = text
        self._prepared_prompt = prepared
        self._streaming = StreamingAssistant(model=self._model)
        self._blocks = {}
        self._tool_args = {}
        self._tool_outputs = {}
        self._tool_images = {}
        self._failed_tools = set()
        self._agents = {}
        self._turn_usage = {}
        params = {
            "sessionId": self._session_id,
            "prompt": [
                {"type": "text", "text": prepared.text},
                *kimi_blocks(text, carryover=prepared.carryover_images),
            ],
        }
        if not self._send("session/prompt", params):
            self.end_input()
            self.emit("error", "Kimi delivery is uncertain. This Work remains blocked until provider-backed recovery confirms the outcome.")
            return MessageDelivery("uncertain")
        self._prompt_rpc_id = self._rpc_seq
        self._root_turn_id = f"acp-prompt-{self._prompt_rpc_id}"
        self._last_activity = time.monotonic()
        return MessageDelivery("accepted")

    def _accept_prompt(self, native_turn_id: str) -> bool:
        if self._accounting_failed:
            return False
        if self._accepted or not self.execution_attempt_id:
            return self._accepted
        if not native_turn_id or not self._session_id or not self._record_execution_acceptance(
                ExecutionAcceptanceEvidence(accepted_turn_id=native_turn_id,
                provider_request_key=self.execution_attempt_id, native_binding_id=self._session_id)):
            self._hold_accounting_failure("Helios could not record Kimi acceptance. This Work remains blocked.")
            return False
        try:
            self._transcript.note_user_text(self._pending_text)
        except Exception:
            self._hold_accounting_failure("Helios could not save the accepted Kimi prompt. This Work remains blocked.")
            return False
        self._accepted = True
        self._accepted_turn_id = native_turn_id
        if self._prepared_prompt is not None:
            self._prepared_prompt.mark_sent()
            self._prepared_prompt = None
        self._pending_text = ""
        self._accept_uncertain_queue_delivery()
        self.emit("delivery-confirmed")
        return True

    def _dispatch_message(self, msg: dict[str, Any]) -> bool:
        if not isinstance(msg, dict):
            return False
        self._last_activity = time.monotonic()
        if "method" in msg and "id" in msg:
            if not self._stopped:
                self._on_client_request(msg)
            return False
        if "id" in msg and ("result" in msg or "error" in msg):
            method = self._pending_rpc.pop(msg["id"], "")
            change = self._setting_changes.pop(msg["id"], None)
            if change is not None:
                config_id, value, callback = change
                if "error" not in msg:
                    if config_id == "model":
                        self._model = value
                        self._model_change_fenced_reason = ""
                    elif config_id == "thinking":
                        self._effort = value
                    elif config_id == "mode":
                        self._permission_mode = value
                        self._permission_change_fenced_reason = ""
                    self._notify(callback, True)
                else:
                    if (config_id, value) == ("mode", "plan"):
                        # _leave_plan_mode_first() already moved Kimi to its default mode.
                        self._startup_mode_pending = True  # holds the next prompt until it is back
                        self._send("session/set_mode", {
                            "sessionId": self._session_id, "modeId": _MODES[self._permission_mode]})
                    self._notify(callback, False, str((msg.get("error") or {}).get("message") or "Kimi refused the setting")[:200])
                return False
            if "error" in msg:
                detail, _ = scrub_sensitive(str((msg.get("error") or {}).get("message") or "request failed"))
                if method in ("initialize", "session/new", "session/resume"):
                    self._protocol_failure(f"Kimi refused to start: {detail[:400]}")
                elif method == "session/set_mode":
                    self._permission_change_fenced_reason = f"Kimi refused permission mode {self._permission_mode}: {detail[:200]}"
                    self.end_input()
                    self.emit("error", self._permission_change_fenced_reason)
                elif method == "session/prompt" and self.execution_attempt_id:
                    self._finish_turn("failed", error_text=detail[:400])
                elif method:
                    self.emit("error", detail[:400])
                return False
            result = msg.get("result")
            if method == "initialize":
                capabilities = result.get("agentCapabilities") if isinstance(result, dict) else None
                if not isinstance(capabilities, dict) or not capabilities.get("loadSession"):
                    self._protocol_failure("The installed Kimi CLI lacks required ACP session support.")
                else:
                    self._begin_session()
            elif method in ("session/new", "session/resume"):
                self._on_session_bound(result)
            elif method == "session/set_mode":
                self._startup_mode_pending = method in self._pending_rpc.values()
                self._deliver_startup_prompt()
            elif method == "session/fork" and isinstance(result, dict):
                fork_id = str(result.get("sessionId") or "")
                self.emit("thread-forked", {"source_thread_id": self._session_id, "thread_id": fork_id})
            elif method == "session/prompt":
                stop_reason = str((result or {}).get("stopReason") or "end_turn") if isinstance(result, dict) else "end_turn"
                usage = (result or {}).get("usage") if isinstance(result, dict) else None
                if isinstance(usage, dict):
                    self._record_usage(usage)
                terminal = {"end_turn": "completed", "cancelled": "cancelled"}.get(stop_reason, "failed")
                self._finish_turn(terminal, error_text="" if terminal != "failed" else {
                    "max_tokens": "Kimi reached its response limit before finishing.",
                    "refusal": "Kimi declined this request.",
                }.get(stop_reason, "Kimi ended the turn without confirming completion."))
            return False
        if msg.get("method") == "session/update":
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if params.get("sessionId") == self._session_id:
                self._on_update(params.get("update") if isinstance(params.get("update"), dict) else {})
        return False

    def _on_update(self, update: dict) -> None:
        kind = str(update.get("sessionUpdate") or "")
        if kind == "agent_message_chunk":
            text = _content_text(update.get("content"))
            if text.startswith(_COMPACTION_STARTED):
                self._compacts_by_itself = True  # it never announces a manual /compact
            elif text == _COMPACTION_CANCELLED:
                self._compacts_by_itself = False
            elif done := _COMPACTION_DONE.fullmatch(text):
                self.emit("context-compacted", {
                    "trigger": "auto" if self._compacts_by_itself else "manual",
                    **{f"{key}_tokens": int(done[key].replace(",", "")) for key in ("pre", "post")}})
                self._compacts_by_itself = False
                return
        if not kind or not self.execution_attempt_id:
            return
        if kind == "available_commands_update":
            commands = update.get("availableCommands") or []
            self.emit("capabilities-updated", {"tools": list(self.init_tools),
                      "mcp_servers": list(self.init_mcp_servers), "commands": commands,
                      "config_options": copy.deepcopy(self._config_options)})
            return
        if not self._root_turn_id:
            return
        self._accept_prompt(self._root_turn_id)
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            text = _content_text(update.get("content"))
            if text and self._streaming is not None:
                self._append_text("thinking" if kind == "agent_thought_chunk" else "text", text)
                self.emit("assistant-streaming", self._streaming)
        elif kind in ("tool_call", "tool_call_update"):
            self._on_tool_call(update)
        elif kind == "plan":
            entries = update.get("entries") or []
            self.emit("plan-updated", {"source": "turn", "plan": entries})
        elif kind == "config_option_update":
            options = update.get("configOptions") or []
            if isinstance(options, list):
                self._config_options = [dict(row) for row in options if isinstance(row, dict)]
        elif kind == "current_mode_update":
            self.emit("activity-updated", {"category": "mode", "message": str(update.get("currentModeId") or "")})
        elif kind == "usage_update":
            usage = update.get("usage") if isinstance(update.get("usage"), dict) else update
            self._record_usage(usage)
            used = usage.get("usedTokens", usage.get("totalTokens"))
            size = usage.get("size") or usage.get("contextWindow")
            if type(used) is int and used >= 0:
                if type(size) is int and size > 0:
                    self._reported_context_window = (self._model, size)
                model, previous = self._reported_context_window
                window = previous if model == self._model else model_catalog.context_window_for(self._model)
                self.emit("usage-updated", used, window)
        elif kind == "compaction":
            self.emit("context-compacted", update)

    def _append_text(self, kind: str, text: str) -> None:
        """Grow the message or thought in progress, or start the next one.

        Kimi sends no message IDs. A tool call, or a switch between thinking and
        writing, is the only sign that one message ended and another began.
        """
        blocks = self._streaming.blocks
        notice = kind == "text" and text.startswith(_COMPACTION_NOTICES)
        if notice:
            kind = "commentary"
        if notice or not blocks or blocks[-1].type != kind:
            if kind == "text":
                self._demote_narration()
            blocks.append(Block(type=kind))
        blocks[-1].text += text

    def _demote_narration(self) -> None:
        """Turn "Next, I'll run the tests." into a work update once a newer message starts.

        Anything longer may be a finding, so it stays in the visible answer.
        """
        ran_tool = False
        for block in reversed(self._streaming.blocks):
            if block.type == "text":
                text = block.text.strip()
                if ran_tool and len(text) <= _NARRATION_CHARS and "\n" not in text:
                    block.type = "commentary"
                return
            ran_tool = ran_tool or block.type == "tool_use"

    def _on_tool_call(self, update: dict) -> None:
        tool_id = str(update.get("toolCallId") or "")
        if not tool_id or self._streaming is None:
            return
        status = str(update.get("status") or "")
        raw_input = update.get("rawInput") if isinstance(update.get("rawInput"), dict) else {}
        block = self._blocks.get(tool_id)
        if status in {"pending", "in_progress"}:
            # An open call's content is its arguments so far, never output.
            text = _content_text(update.get("content"))
            if text and not raw_input:
                self._tool_args[tool_id] = text
                if block is not None and "title" not in update:
                    # Nothing on the card changed, but Kimi is not quiet either.
                    self.emit("assistant-streaming", self._streaming)
                    return
        if block is None:
            block = Block(type="tool_use", tool_use_id=tool_id)
            self._blocks[tool_id] = block
            self._streaming.blocks.append(block)
        if raw_input or not block.tool_use_name:
            title = str(update.get("title") or update.get("kind") or "Tool")
            name, parsed = _normalize_tool(
                block.tool_use_name or _frame_tool_name(update, raw_input) or title, raw_input)
            block.tool_use_name = name
            block.tool_use_input_json = json.dumps(
                parsed or ({} if status == "pending" else {"title": title}))
        name = block.tool_use_name
        if raw_input:
            self._tool_args[tool_id] = json.dumps(raw_input)
        if status not in {"pending", "in_progress"}:
            text = _tool_output(update, name)
            if text or status:
                self._tool_outputs[tool_id] = text or self._tool_outputs.get(tool_id, "")
            images = images_in([update.get("content"), update.get("rawOutput")])
            if images:
                self._tool_images[tool_id] = images
        if status in {"completed", "failed", "cancelled"}:
            if status == "failed":
                self._failed_tools.add(tool_id)
            self._agents.pop(tool_id, None)
        elif status != "pending" and name in {"Agent", "AgentSwarm"}:
            label = str(raw_input.get("description") or name)
            self._agents.setdefault(tool_id, {
                "status": "working", "name": label, "role": str(raw_input.get("subagent_type") or label),
                "message": "", "tool": "subagent", "task_id": tool_id})
        self.emit("assistant-streaming", self._streaming)
        self.emit("agents-updated", copy.deepcopy(self._agents))
        if status in {"completed", "failed", "cancelled"}:
            self.emit("activity-updated", {"category": "phase", "phase": "requesting"})

    def _record_usage(self, usage: Any) -> None:
        if not isinstance(usage, dict):
            return
        aliases = {"inputTokens": "input_tokens", "outputTokens": "output_tokens",
                   "reasoningTokens": "reasoning_output_tokens", "cachedReadTokens": "cache_read_input_tokens",
                   "totalTokens": "total_tokens"}
        for source, target in aliases.items():
            value = usage.get(source)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                self._turn_usage[target] = value

    def _on_client_request(self, msg: dict) -> None:
        method = str(msg.get("method") or "")
        request_id = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        for token, asked in self._pending_requests.items():
            if asked.request.get("id") == request_id:
                # The user is looking at that request. Another one under the
                # same ID must collect neither their answer nor its option IDs.
                if asked.request != msg:
                    del self._pending_requests[token]
                    self._respond_error(request_id, -32600, "Helios already shows a request with this ID.")
                    self.emit("interaction-resolved", token)
                return
        if method == "session/request_permission":
            tool, options, kind = _read_permission(params)
            # Plan reviews and questions always reach the user, whatever the mode.
            if kind == "tool" and self._permission_mode in {"bypassPermissions", "plan", "dontAsk"}:
                wanted = ("allow_once", "allow_always") if self._permission_mode == "bypassPermissions" \
                    else ("reject_once", "reject_always")
                chosen = next((row["optionId"] for want in wanted for row in options
                               if row.get("kind") == want), "")
                self._respond_permission(request_id, chosen)
                return
            block = self._blocks.get(str(tool.get("toolCallId") or ""))
            arguments = self._tool_arguments(tool)
            if kind == "tool" and block is not None and arguments:
                # Kimi repeats them only after the answer, but the card can name the action now.
                block.tool_use_name, arguments = _normalize_tool(block.tool_use_name, arguments)
                block.tool_use_input_json = json.dumps(arguments)
                self.emit("assistant-streaming", self._streaming)
            build = {"tool": self._approval_payload, "plan": self._plan_payload,
                     "question": _permission_question}[kind]
            self._ask_user(msg, build(tool, options), streamed=block is not None)
        elif method == "elicitation/create":
            call = self._tool_arguments(params)
            form = _form_question_payload(params, call.get("questions"))
            self._ask_user(msg, form or self._question_payload(params), form,
                           streamed=str(params.get("toolCallId") or "") in self._blocks,
                           background=call.get("background") is True)
        elif method in ("fs/read_text_file", "fs/write_text_file", "terminal/create"):
            self._respond_error(request_id, -32601, "Helios leaves filesystem and terminal execution to the Kimi CLI.")
        else:
            self._respond_error(request_id, -32601, f"Unsupported ACP client method: {method}")

    def _ask_user(self, msg: dict, payload: dict, form: dict | None = None,
                  *, streamed: bool, background: bool = False) -> None:
        """Show a request. Its token names this one dialog, so a late click never reaches another.

        Kimi streams the calls of the running turn before it asks, and no others.
        """
        self._dialogs_shown += 1
        token = f"kimi-{self._dialogs_shown}"
        self._pending_requests[token] = _Asked(msg, self._root_turn_id if streamed else "", background, form)
        self.emit("question-asked", payload, token)

    def _respond_permission(self, request_id: Any, option_id: str) -> bool:
        return self._respond(request_id, {"outcome": (
            {"outcome": "selected", "optionId": option_id} if option_id else {"outcome": "cancelled"})})

    def _tool_arguments(self, tool: dict) -> dict:
        """The arguments of a call awaiting approval, which Kimi streams before it asks."""
        try:
            parsed = json.loads(self._tool_args.get(str(tool.get("toolCallId") or ""), ""))
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _approval_payload(self, tool: dict, options: list[dict]) -> dict:
        """The exact command, diff or arguments, with one button per choice."""
        name, arguments = _normalize_tool(str(tool.get("title") or "this tool"), self._tool_arguments(tool))
        rows = tool.get("content") if isinstance(tool.get("content"), list) else []
        diff = next((row for row in rows if isinstance(row, dict) and row.get("type") == "diff"), None)
        if diff is not None:
            # Carries the resolved path, and is all there is when a sub-agent asks.
            arguments = {**arguments, "file_path": str(diff.get("path") or ""),
                         "old_string": str(diff.get("oldText") or ""),
                         "new_string": str(diff.get("newText") or "")}
        path = str(arguments.get("file_path") or "")
        overwrites = arguments.get("mode") != "append"
        notes = [note for note, applies in (
            (f"Working directory: {arguments.get('cwd') or self._cwd}", name == "Bash" and arguments),
            ("Runs in the background.", arguments.get("run_in_background")),
            ("Changes every match in the file.", name == "Edit" and arguments.get("replace_all")),
            ("Replaces the existing file." if overwrites else "Adds to the end of the existing file.",
             name == "Write" and path and os.path.isfile(os.path.join(self._cwd, path))),
        ) if applies]
        if name == "Bash" and isinstance(arguments.get("command"), str):
            detail = {"kind": "code", "title": "Command", "text": arguments["command"]}
        elif arguments:
            detail = _approval_detail(name, arguments) or {
                "kind": "code", "title": "Arguments", "text": json.dumps(
                    redact_arguments(arguments), ensure_ascii=False, indent=2, default=str)}
        else:
            # Kimi cuts this line at 50 characters, so consent must not imply more.
            summary = _content_text(rows).removeprefix(_APPROVAL_PREFIX)
            detail = {"kind": "code", "title": "Summary", "text": summary or name}
            notes.append("A sub-agent asked, and Kimi shares only this summary. It may be cut short.")
        server, _, remote_tool = name.removeprefix("mcp__").partition("__")
        action = "run this command" if name == "Bash" else (
            f"{name.lower()} {os.path.basename(path)}" if path and name in {"Read", "Write", "Edit"}
            else f"use {remote_tool} from {server}" if name.startswith("mcp__") and remote_tool
            else f"use {name}")
        choices = _approval_choices(options)
        return {
            "presentation": "tool-approval",
            "allowOther": False,
            "requireExplicitChoice": True,
            "caption": "\n".join(notes),
            "detail": detail,
            "grantScope": (f"“{_APPROVAL_LABELS['allow_always']}” stops Kimi asking about "
                           f"{_session_scope(name, arguments)}."
                           if _APPROVAL_LABELS["allow_always"] in choices else ""),
            "questions": [{"header": "Tool approval", "question": f"Allow Kimi to {action}?",
                           "options": list(choices)}],
        }

    def _plan_payload(self, tool: dict, options: list[dict]) -> dict:
        """The proposed plan as a document, with its approaches as buttons."""
        rows = tool.get("content") if isinstance(tool.get("content"), list) else []
        plan = "\n\n".join(text for row in rows if (text := _content_text(row))
                           and not text.startswith(_APPROVAL_PREFIX))
        if plan.startswith("Plan saved to: "):  # a file inside Kimi's own session folder
            plan = plan.partition("\n\n")[2]
        approaches = self._tool_arguments(tool).get("options")
        described = {str(row.get("label")).strip(): str(row.get("description") or "")
                     for row in approaches if isinstance(row, dict)} if isinstance(approaches, list) else {}
        names = {row["optionId"]: row["name"] for row in options}
        listed = [f"- **{name}:** {described[name]}" for name in names.values() if described.get(name)]
        if listed:
            plan = "\n".join((plan.rstrip(), "\n### Approaches\n", *listed))
        ways = [name for option_id, name in names.items() if option_id not in {"plan_revise", "plan_reject_and_exit"}]
        return {
            "presentation": "plan-review",
            "allowOther": True,
            "requireExplicitChoice": True,
            "detail": {"kind": "markdown", "text": plan} if plan.strip() else None,
            "feedback": names.get("plan_revise", ""),
            "suggested": ways[0] if len(ways) == 1 else "",
            # The model names its approaches, even "Deny". The button says what a click does.
            "approvalButtonLabels": {
                name: f"Start: {name}" for option_id, name in names.items() if option_id.startswith("plan_opt_")},
            "questions": [{
                "header": "Plan review",
                "question": ("Choose an approach to start the work, or say what should change."
                             if len(ways) > 1 else "Approve this plan to start the work, or say what should change."),
                "options": [{"label": name, "description": described.get(name) or _PLAN_CHOICES.get(option_id, "")}
                            for option_id, name in names.items()]}],
        }

    def _question_payload(self, params: dict) -> dict:
        questions = params.get("questions") if isinstance(params.get("questions"), list) else [params]
        rows = []
        for question in questions:
            if not isinstance(question, dict):
                continue
            options = question.get("options") or []
            rows.append({"question": str(question.get("question") or question.get("message") or "Kimi requested input"),
                         "header": str(question.get("header") or "Kimi"),
                         "multiSelect": bool(question.get("multiSelect")),
                         "options": [{"label": str(row.get("label") or row.get("name") or row.get("value") or ""),
                                      "description": str(row.get("description") or "")}
                                     for row in options if isinstance(row, dict)]})
        return {"questions": rows}

    def answer_question(self, token: str, answer: Any) -> None:
        asked = self._pending_requests.pop(token, None)
        if asked is None:
            return
        request, turn, background, form = asked
        # A question asked in the background outlives its turn. No turn waits for the reply then.
        asking = self._is_busy and turn == self._root_turn_id
        request_id = request["id"]
        method = request.get("method")
        params = request.get("params") if isinstance(request.get("params"), dict) else {}
        if method == "session/request_permission":
            option_id, own_words = _permission_answer(params, answer)
            if own_words:
                self._say_next(own_words, stop_turn=asking)
            if self._respond_permission(request_id, option_id) and (
                    option_id.startswith("plan_") and option_id != "plan_revise"):
                self._plan_mode_ended()
        elif method == "elicitation/create":
            if form is None:
                if answer is None:
                    self._respond(request_id, {"action": "cancel"})
                else:
                    self._respond(request_id, {"action": "accept", "content": (
                        answer if isinstance(answer, dict) else {"answer": answer})})
                return
            answers = _form_answers(form, answer)
            rows = form["questions"]
            listed = answers is not None and all(_is_listed(row, answers[row["id"]]) for row in rows)
            waits = asking or not turn  # a turn that Kimi started by itself never ends without a reply
            if answers is not None and not (waits and listed):
                self._say_next(_own_words_message(
                    [(row, answers[row["id"]]) for row in rows], form["caption"]), stop_turn=asking and not background)
            if waits:  # any later reply makes Kimi start a turn that it reports to no client
                self._respond(request_id, {"action": "accept", "content": {
                    row["id"]: answers[row["id"]] if row["multiSelect"] else answers[row["id"]][0]
                    for row in rows}} if listed else {"action": "cancel"})

    def _say_next(self, text: str, *, stop_turn: bool) -> None:
        """Send ``text`` as a message of its own.

        Kimi reads nothing new while it works. Left running after its dialog
        closes, the turn that asked acts on a guess before it sees the user's
        own words, so that turn stops and ``text`` goes ahead of the queue.
        A later turn does other work and runs to its end, and so does one that
        asked in the background. ``text`` then waits in line.
        """
        self.emit("reply-queued", self.queue_user_text(text, first=stop_turn), text)
        if stop_turn:
            self._stopped_for_reply = True
            self._send("session/cancel", {"sessionId": self._session_id}, notify=True)
        elif not self._is_busy:
            self._flush_user_queue()

    def _retire_pending_requests(self, turn: str = "") -> None:
        """Close every dialog, or only those that hold up ``turn``."""
        for token, asked in list(self._pending_requests.items()):
            if not turn or (asked.turn == turn and not asked.background):
                del self._pending_requests[token]
                self.emit("interaction-resolved", token)

    def _finish_turn(self, terminal: str, *, error_text: str = "") -> None:
        # A turn cannot complete while a dialog holds it up. What was asked in the
        # background or by an agent beside it still waits, however the turn ends.
        if terminal != "completed":
            self._retire_pending_requests(self._root_turn_id)
        replying, self._stopped_for_reply = self._stopped_for_reply and terminal == "cancelled", False
        if not self.execution_attempt_id:
            return
        if not self._accept_prompt(self._accepted_turn_id or self._root_turn_id):
            return
        # Kimi puts a prompt behind a turn that it started itself and reports neither.
        # Some CLI errors look the same. Do not call that a success or send what waits.
        if terminal == "completed" and self._streaming is not None and not self._streaming.blocks:
            terminal = "failed"
            error_text = (
                "Kimi ended the turn without a reply or visible work. If a background task had just "
                "finished, Kimi answered there, where Helios cannot see it, so ask it to repeat. "
                "Otherwise check the connection before retrying.")
        subtype = {"completed": "success", "cancelled": "aborted"}.get(terminal, "error")
        if self._streaming is not None:
            turn = self._streaming.to_turn()
            for tool_use in turn.tool_uses:
                output = self._tool_outputs.get(tool_use.id)
                images = self._tool_images.get(tool_use.id, [])
                if output is None and not images:
                    self._failed_tools.add(tool_use.id)
                    output = "The turn ended before this call finished."
                turn.tool_results.append(ToolResult(tool_use_id=tool_use.id, content=output or "",
                                        is_error=tool_use.id in self._failed_tools, images=images))
            if turn.content or turn.tool_uses:
                if not self._record_execution_contribution(turn):
                    self._hold_accounting_failure("Helios could not save the Kimi response. This Work remains blocked.")
                    return
                try:
                    self._transcript.append_assistant(turn, model=self._model)
                except Exception:
                    self._hold_accounting_failure("Helios could not save the Kimi transcript. This Work remains blocked.")
                    return
                self.emit("turn-appended", turn)
        receipt_status = {"success": "completed", "aborted": "aborted", "error": "failed"}[subtype]
        if not self._finish_execution_with_evidence(ExecutionTerminalEvidence(
                evidence_type="provider_terminal", status=receipt_status,
                reason_code=f"provider_result.{subtype}", provider_status=terminal or subtype,
                request_id=self.execution_attempt_id, turn_id=self._accepted_turn_id,
                native_id=self._session_id, usage=self._turn_usage, queue_disposition="released")):
            self._hold_accounting_failure("Helios could not finish the Kimi execution receipt. This Work remains blocked.")
            return
        self._is_busy = False
        self._streaming = None
        self._blocks = {}
        self._tool_args = {}
        self._tool_outputs = {}
        self._tool_images = {}
        self._prompt_rpc_id = None
        self._last_activity = time.monotonic()
        result = {"subtype": subtype, "usage": self._turn_usage, "turn_usage": self._turn_usage}
        if error_text:
            result["error"] = error_text
            self.emit("error", error_text[:2000])
        self.emit("turn-status-updated", {
            "turnId": self._root_turn_id, "status": "completed" if replying else terminal or subtype})
        self.emit("result", result)
        if (subtype == "success" or replying) and not self._stopped:
            self._flush_user_queue()

    def _hold_accounting_failure(self, message: str) -> None:
        self._accounting_failed = True
        self._accepting_input = False
        self._finish_predispatch_attempt()
        self.emit("error", message)

    def _protocol_failure(self, message: str) -> None:
        self._finish_predispatch_attempt()
        self.emit("error", message)
        self.stop()

    def stop(self, *, interrupt: bool = True) -> None:
        self._stopped = True
        self._accepting_input = False
        self._retire_pending_requests()
        self._finish_predispatch_attempt()
        if interrupt and self._session_id and self._is_busy:
            self._send("session/cancel", {"sessionId": self._session_id}, notify=True)
        proc = self._proc
        ident = getattr(self, "_child_identity", None)
        if proc is not None and proc.poll() is None:
            group_token = getattr(self, "_child_group_token", None)
            descendants = (
                snapshot_group_descendants(ident.pid, ident.pid, ident.start_ticks)
                if ident is not None
                else ()
            )
            if descendants:
                self._stopped_descendants = descendants
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
            reap_kwargs: dict[str, Any] = {}
            if ident is not None:
                wake_if_stopped(
                    ident.pid,
                    ident.pid,
                    expected_start_ticks=ident.start_ticks,
                    expected_descendants=descendants,
                    expected_group_token=group_token,
                )
                reap_kwargs = {
                    "start_ticks": ident.start_ticks,
                    "group_token": group_token,
                    "descendants": descendants,
                }
            elif group_token is not None:
                reap_kwargs = {"group_token": group_token}
            threading.Thread(
                target=self._reap_stopped,
                args=(proc,),
                kwargs=reap_kwargs,
                daemon=True,
            ).start()

    def process_tree_target(self) -> ProcessTreeTarget | None:
        ident = getattr(self, "_child_identity", None)
        if ident is None:
            return None
        proc = self._proc
        return ProcessTreeTarget(
            pid=ident.pid,
            pgid=ident.pid,
            start_ticks=ident.start_ticks,
            poll=proc.poll if proc is not None else None,
            provider="kimi",
            group_token=getattr(self, "_child_group_token", None),
            descendants=(
                *getattr(self, "_stopped_descendants", ()),
                *snapshot_group_descendants(ident.pid, ident.pid, ident.start_ticks),
            ),
        )

    @staticmethod
    def _reap_stopped(
        proc: subprocess.Popen,
        *,
        start_ticks: int | None = None,
        group_token: str | None = None,
        descendants: tuple[tuple[int, int], ...] = (),
    ) -> None:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        pid = getattr(proc, "pid", None)
        if not (isinstance(pid, int) and pid > 1):
            return
        if start_ticks is None and group_token is None:
            return
        target = ProcessTreeTarget(
            pid=pid,
            pgid=pid,
            start_ticks=start_ticks,
            provider="kimi",
            group_token=group_token,
            descendants=descendants,
        )
        status, target = inspect_process_tree(target)
        if status == "live":
            reap_process_trees(
                [target],
                timeout=0.0,
                kill_wait=0.25,
                send_term=False,
                unregister=True,
            )
        elif status in ("dead", "recycled"):
            unregister_if_dead(
                pid,
                pgid=pid,
                start_ticks=start_ticks,
                group_token=group_token,
                descendants=target.descendants,
            )

    def stop_task(self, actor_id: str) -> bool:
        return False

    def _on_exit(self, code: int) -> bool:
        self._accepting_input = False
        ident = getattr(self, "_child_identity", None)
        if ident is not None:
            unregister_if_dead(
                ident.pid,
                pgid=ident.pid,
                start_ticks=ident.start_ticks,
                group_token=getattr(self, "_child_group_token", None),
            )
        self._retire_pending_requests()
        self._finish_predispatch_attempt()
        pending_settings = list(self._setting_changes.values())
        self._setting_changes.clear()
        for _cfg, _val, callback in pending_settings:
            self._notify(callback, False, "Kimi exited before confirming the setting")
        if self.execution_attempt_id:
            self.emit("error", "Kimi exited without a confirmed terminal receipt. This Work remains blocked; its input will not be replayed.")
        else:
            self._is_busy = False
        if code and self._stderr and not self._stopped:
            self.emit("error", self._stderr.strip())
        self.emit("exited", code)
        return False
