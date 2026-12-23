"""Muse (Meta) native sessions through `muse serve` (MSP v1).

One serve host per driver, newline JSON-RPC 2.0 over stdio. The handshake is
`initialize` + `initialized`; `session/start|resume` auto-subscribes the
connection, so no `view/subscribe` is needed for a fresh session. Native
session/turn identities, Work admission and terminal receipts govern every
turn, exactly as for the other native drivers.

Deliberately simple: approvals and user-input prompts reuse Helios's existing
question dialog (the decision travels as `approval/decide` /
`userInput/answer`), and subagent/workflow items feed the same
`agents-updated` snapshot the Claude driver emits, so the dock animations are
shared rather than reimplemented. Reminder children are host housekeeping
and never surface as delegated work.
"""

from __future__ import annotations

import copy
import json
import os
import signal
import subprocess
import textwrap
import threading
import time
from functools import partial
from typing import Any

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GObject

from helios.backend.effort_policy import EffortPolicyMixin
from helios.backend.attachments import muse_inputs
from helios.backend import model_catalog
from helios.backend.muse_binary import MuseBinaryNotFound, find_muse_binary
from helios.backend import browser_tools, muse_env
from helios.backend.muse_env import CLIENT_NAME, uuid7
from helios.backend.process.approvals import (
    ALLOW_ONCE,
    ALLOW_SESSION,
    DENY,
    approval_payload,
    label_choices,
)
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
from helios.backend.process.env_scrub import (
    MUSE_AUTH_ENV,
    NORVI_TRACKER_ENV,
    scrubbed_child_env,
)
from helios.backend.process.acknowledged_delivery import JsonRpcDeliveryMixin
from helios.backend.process.message_queue import (
    ExecutionAcceptanceEvidence, ExecutionDispatchEvidence,
    ExecutionTerminalEvidence, MessageDelivery, RequiredPromptContextError,
)
from helios.backend.process.streaming import Block, StreamingAssistant
from helios.backend.process.muse_questions import question_payload, translate_answers as _translate_answers
from helios.backend.project_perms import (
    PERMISSION_MODES,
    effective_execution_mode,
    execution_mode_restriction_reason,
    is_home_cwd,
)
from helios.backend.rate_limits import muse_rate_limit_rows
from helios.backend.sensitive_text import scrub_sensitive
from helios.backend.transcript import ToolResult, images_in
from helios.log import get_logger

_log = get_logger("muse-driver")

_HELD_PROMPT_STOPPED = "Stopped before your message reached Muse. It is back in the composer."
_HELD_PROMPT_HOST_FAILED = (
    "Muse's resumed turn did not finish, so your message was not sent. "
    "It is back in the composer.")

_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")

# Helios permission mode -> MSP ApprovalMode (selected on the wire).
_APPROVAL_MODES = {
    "default": "promptUnmatched",
    "acceptEdits": "onRequest",
    "auto": "onRequest",
    "bypassPermissions": "allowAll",
    "plan": "denyUnmatched",
    "dontAsk": "denyUnmatched",
}

# Helios permission mode -> MSP built-in PermissionProfile (amendment 42624).
# Setting approvalMode alone only records `runtime.approval_reconfigure` on the
# parent session while leaving `permission_profile_committed` at launch
# overrides (`on_request` / `human`), which spawned subagents and workflows
# inherit. Selecting the profile commits both parent and child posture.
_PERMISSION_PROFILES = {
    "default": ":ask-me",
    "acceptEdits": ":ask-me",
    "auto": ":auto-review",
    "bypassPermissions": ":unrestricted",
    "plan": ":read-only",
    "dontAsk": ":ask-me",
}

# Muse tool name -> Helios tool-card vocabulary (Claude names). Unknown
# tools pass through unchanged and render as generic cards.
_TOOL_NAMES = {
    "read_file": "Read", "write_file": "Write", "edit_file": "Edit",
    "bash": "Bash", "search": "Grep", "web_search": "WebSearch",
    "web_fetch": "WebFetch", "subagent_spawn": "Agent",
    "workflow": "Workflow", "write_todos": "TodoWrite",
}


def _normalize_tool(name: str, args: Any) -> tuple[str, dict]:
    parsed = args if isinstance(args, dict) else {}
    display = _TOOL_NAMES.get(name, name)
    if name in ("read_file", "write_file", "edit_file") and "path" in parsed:
        parsed = dict(parsed)
        parsed.setdefault("file_path", parsed.get("path"))
    if name == "edit_file":
        parsed = dict(parsed)
        parsed.setdefault("old_string", parsed.get("find", ""))
        parsed.setdefault("new_string", parsed.get("replace", ""))
    return display, parsed


def _parse_args(raw: Any) -> Any:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"_raw": raw}
    return {}


_SHARED_LABELS = {
    ("approved", "once"): ALLOW_ONCE,
    ("approvedForSession", "session"): ALLOW_SESSION,
    ("denied", "once"): DENY,
    ("abort", "once"): DENY,
}


def _approval_choices(params: dict) -> dict[str, dict]:
    """Button label -> Muse's own choice. There is always a Deny, empty if Muse has none."""
    rows = [row for row in params.get("availableChoices") or [] if isinstance(row, dict) and row.get("choiceId")]
    choices = label_choices(
        (_SHARED_LABELS.get((str(row.get("decision")), str(row.get("scope") or "once")), ""),
         str(row.get("label") or row["choiceId"]).strip(), row)
        for row in rows)
    deny = choices.pop(DENY, None) or next(
        (row for row in rows if str(row.get("decision")) in {"denied", "abort", "deniedPolicyAmendment"}), {})
    return {**choices, DENY: deny}


def _scope_text(label: str, choice: dict, open_parts: int) -> str:
    """What an answer covers beyond this one request."""
    if str(choice.get("scope") or "once") == "once":
        return ""
    rule = str(choice.get("rulePreview") or "requests like this")
    covers = "applies" if rule == label else f"covers {rule}"
    lasts = "until this chat ends" if choice["scope"] == "session" else "from now on, and is saved to disk"
    rest = " Muse then asks about the rest of the command." if open_parts > 1 else ""
    return f"“{label}” {covers} {lasts}.{rest}"


def _command_parts(params: dict) -> list[dict]:
    """The parts of a compound command. Muse wants an answer for each of them."""
    subject = params.get("subject")
    parts = subject.get("stages") if isinstance(subject, dict) else None
    return [part for part in parts or [] if isinstance(part, dict)]


def _action_shown(params: dict) -> dict:
    """What Muse says it will do, without the state of the parts."""
    return {key: value for key, value in (params.get("subject") or {}).items() if key != "stages"}


def _part_note(params: dict) -> str:
    """Names the part in question, once an earlier part is settled."""
    parts = _command_parts(params)
    for number, part in enumerate(parts[1:], 2):
        if part.get("requirementId") == params.get("currentRequirementId"):
            words = textwrap.shorten(" ".join(map(str, part.get("argv") or [])), 160, placeholder=" …")
            return f"Muse asks about part {number} of {len(parts)}: {words}"
    return ""


class MuseDriverSpawnError(RuntimeError):
    """Native Muse session could not be started."""


# The tracker grant every interactive provider gets (Infisical stays Claude-only).
MUSE_INTERACTIVE_ENV = MUSE_AUTH_ENV | NORVI_TRACKER_ENV


def serve_args(model: str, permission_mode: str) -> list[str]:
    """`muse serve` argv; sandbox posture is fixed at spawn, never on the wire."""
    args = ["serve", "--provider", "meta", "--model", model, "--trust-workspace"]
    if permission_mode == "plan":
        args += ["--disable-write", "--disable-shell"]  # honestly read-only
    elif permission_mode == "bypassPermissions":
        # Bypass = full access, like Codex danger-full-access. Also the only
        # working shell on Ubuntu: Muse rejects stock bwrap (no
        # --ro-bind-symlink) and its embedded bwrap is denied a user namespace.
        args.append("--disable-sandbox")
    return args


class MuseServeDriver(EffortPolicyMixin, JsonRpcDeliveryMixin, GObject.Object):
    display_name = "muse"
    provider = "muse"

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
        "background-tasks-changed": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "native-goal-updated": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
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
        self._execution_restart_required = False
        self._effort = effort if effort in _EFFORTS else ""
        self._permission_mode = effective_execution_mode(
            permission_mode, cwd, provider=self.provider)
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
        self._startup_permission_sync: tuple[str, str] | None = None
        self._startup_model = ""  # resumed-model switch owed before the held prompt
        # Host turns that finished before session/resume bound the mirror.
        self._unbound_host_turns: list[tuple[Any, dict]] = []
        self._rpc_seq = 0
        self._pending_rpc: dict[int, str] = {}
        self._root_turn_id = ""
        self._interrupt_requested_turn = ""
        self._turn_usage: dict[str, int] = {}
        self._last_step_usage: dict[str, int] = {}
        self._context_used = 0
        self._context_window = 0
        self._session_mcp = False  # granted at initialize
        self._blocks: dict[str, Block] = {}
        self._summary_part: dict[str, str] = {}
        self._model_changes: dict[int, tuple[str, Any]] = {}
        self._permission_changes: dict[int, dict[str, Any]] = {}
        self._tool_outputs: dict[str, str] = {}
        self._tool_images: dict[str, list] = {}
        self._agents: dict[str, dict[str, str]] = {}
        self._open_tool_calls: dict[str, dict[str, Any]] = {}
        self.background_task_rows: list[dict[str, str]] = []
        self._pending_approvals: dict[str, dict] = {}
        self._answered_approvals: dict[str, tuple[dict, dict]] = {}  # request, choice sent
        self._decisions: dict[int, tuple[str, dict, str]] = {}  # by RPC id, until Muse takes it
        self._pending_inputs: dict[str, dict] = {}
        self._input_commands: dict[int, str] = {}
        self._input_presentations: dict[str, str] = {}
        self._transcript = CodexTranscriptWriter(cwd, provider=model_catalog.PROVIDER_MUSE)
        self.init_tools: list[str] = []
        self.init_mcp_servers: list[dict[str, Any]] = []

    @property
    def observed_agent_root_turn_id(self) -> str:
        return self._root_turn_id

    def observed_agent_snapshot(self) -> dict:
        return copy.deepcopy(self._agents)

    @property
    def has_background_work(self) -> bool:
        """True while background workflows, subagents, or tool calls remain
        in progress and will wake `muse serve` for a continuation turn."""
        return bool(self.background_task_rows) and self.is_running and not self._stopped

    def _sync_background_tasks(self) -> None:
        rows: list[dict[str, str]] = []
        if not self._stopped:
            for item_id, agent in self._agents.items():
                if ":" in item_id or agent.get("status") not in ("starting", "working"):
                    continue
                name = str(agent.get("name") or agent.get("role") or agent.get("tool") or item_id)
                msg = str(agent.get("message") or "").strip()
                desc = f"{name} — {msg}" if msg and msg != name else name
                rows.append({
                    "task_id": str(agent.get("task_id") or item_id),
                    "task_type": str(agent.get("tool") or "agent"),
                    "description": desc[:200],
                })
            for item_id, tool in self._open_tool_calls.items():
                if not tool.get("background"):
                    continue
                rows.append({
                    "task_id": item_id,
                    "task_type": str(tool.get("task_type") or "local_bash"),
                    "description": str(tool.get("description") or item_id)[:200],
                })
        if rows != self.background_task_rows:
            self.background_task_rows = rows
            self.emit("background-tasks-changed", list(rows))

    def _track_tool_call_lifecycle(self, item: dict, *, status: str, terminal: bool) -> None:
        item_id = str(item.get("itemId") or "")
        if not item_id:
            return
        if terminal or status not in ("", "inProgress"):
            if self._open_tool_calls.pop(item_id, None) is not None:
                self._sync_background_tasks()
            return
        raw_name = str(item.get("tool") or "")
        parsed = _parse_args(item.get("args"))
        args_dict = parsed if isinstance(parsed, dict) else {}
        existing = self._open_tool_calls.get(item_id, {})
        is_bg = bool(
            existing.get("background")
            or item.get("background")
            or item.get("backgroundStatus")
            or raw_name.lower() == "monitor"
            or args_dict.get("run_in_background")
            or args_dict.get("background")
        )
        desc = (
            item.get("title")
            or item.get("statusLine")
            or args_dict.get("description")
            or args_dict.get("command")
            or existing.get("description")
            or raw_name
            or item_id
        )
        task_type = "monitor" if raw_name.lower() == "monitor" else "local_bash"
        self._open_tool_calls[item_id] = {
            "background": is_bg,
            "task_type": task_type,
            "description": str(desc)[:200],
        }
        self._sync_background_tasks()

    def stop_background_task(self, task_id: str) -> bool:
        return self.stop_task(task_id)

    def task_output_path(self, task_id: str) -> str:
        return ""

    # ── wire ────────────────────────────────────────────────────────────────

    @staticmethod
    def _notify(callback, success: bool, detail: str = "") -> None:
        if callback is not None:
            try:
                callback(success, detail)
            except Exception:
                _log.exception("execution-setting callback failed")

    def set_effort(self, key: str, callback=None) -> bool:
        # turn/start carries reasoningEffort, so this is just the next turn's.
        if not isinstance(key, str) or key not in _EFFORTS or not self._effort_is_supported(key):
            self._notify(callback, False, "unknown effort level")
            return False
        self._effort = key
        self._notify(callback, True)
        return True

    @property
    def model_change_pending(self) -> bool:
        return bool(self._model_changes)

    @property
    def permission_change_pending(self) -> bool:
        return bool(self._permission_changes)

    @property
    def execution_restart_required(self) -> bool:
        return self._execution_restart_required

    def permission_change_requires_restart(self, mode: str) -> bool:
        """Sandbox flags (`--disable-sandbox`, `--disable-write --disable-shell`)
        are fixed for a `muse serve` host's lifetime."""
        if mode not in PERMISSION_MODES:
            return False
        if execution_mode_restriction_reason(mode, self._cwd, provider=self.provider):
            return False
        return serve_args(self._model, mode) != serve_args(self._model, self._permission_mode)

    def _apply_permission_sync(
        self,
        mode: str,
        *,
        profile_id: str,
        approval_mode: str,
        callback=None,
    ) -> bool:
        if profile_id:
            if not self._send("session/setPermissionProfile", {
                    "sessionId": self._session_id, "commandId": uuid7(),
                    "profileId": profile_id}):
                self._notify(callback, False, "Muse is not accepting input")
                return False
            self._permission_changes[self._rpc_seq] = {
                "mode": mode,
                "next_approval": approval_mode,
                "callback": callback,
                "mutated": False,
            }
            return True
        if approval_mode:
            if not self._send("session/setApprovalMode", {
                    "sessionId": self._session_id, "commandId": uuid7(),
                    "mode": approval_mode}):
                self._notify(callback, False, "Muse is not accepting input")
                return False
            self._permission_changes[self._rpc_seq] = {
                "mode": mode,
                "next_approval": "",
                "callback": callback,
                "mutated": False,
            }
            return True
        self._permission_mode = mode
        self._permission_change_fenced_reason = ""
        self._notify(callback, True)
        return True

    def set_permission_mode(self, mode: str, callback=None) -> bool:
        """Switch profile and approval mode live when sandbox flags stay identical."""
        if mode not in PERMISSION_MODES:
            self._notify(callback, False, "unknown permission mode")
            return False
        restriction = execution_mode_restriction_reason(
            mode, self._cwd, provider=self.provider)
        if restriction:
            self._notify(callback, False, restriction)
            return False
        if self.permission_change_pending:
            self._notify(callback, False, "another permission change is pending")
            return False
        if self.model_change_pending:
            self._notify(callback, False, "a model change is pending")
            return False
        if not self._permission_change_fenced_reason and mode == self._permission_mode:
            self._notify(callback, True)
            return True
        if self.permission_change_requires_restart(mode):
            self._notify(callback, False, "changing Muse sandbox permissions requires restarting the session")
            return False
        if self._is_busy or not self.is_accepting_input or not self._session_id:
            self._notify(callback, False, "the Muse session is busy")
            return False
        return self._apply_permission_sync(
            mode,
            profile_id=_PERMISSION_PROFILES.get(mode, ":ask-me"),
            approval_mode=_APPROVAL_MODES.get(mode, "promptUnmatched"),
            callback=callback,
        )

    def set_model(self, model: str, callback=None) -> bool:
        """MSP `session/setModel`: durable, applies to subsequent model calls,
        no respawn (probed against `muse serve`, 2026-10-22)."""
        model = model_catalog.canonical_model_id(model) if isinstance(model, str) else ""
        if not model or not model.startswith("muse-"):
            self._notify(callback, False, "unknown model")
            return False
        if self.model_change_pending:
            self._notify(callback, False, "another model change is pending")
            return False
        if self.permission_change_pending:
            self._notify(callback, False, "a permission change is pending")
            return False
        if not self._model_change_fenced_reason and model == self._model:
            self._notify(callback, True)
            return True
        if self._is_busy or not self.is_accepting_input or not self._session_id:
            self._notify(callback, False, "the Muse session is busy")
            return False
        if not self._send("session/setModel", {
                "sessionId": self._session_id, "commandId": uuid7(),
                "model": {"modelId": model}}):
            self._notify(callback, False, "Muse is not accepting input")
            return False
        self._model_changes[self._rpc_seq] = (model, callback)
        return True

    # ── lifecycle ───────────────────────────────────────────────────────────

    def set_delegation_env(self, env: dict[str, str] | None) -> None:
        """Attach scoped delegation environment variables injected after env_scrub."""
        self._delegation_env = dict(env) if env else {}

    def start(self) -> None:
        if not self._model or not self._model.startswith("muse-"):
            raise MuseDriverSpawnError("Choose a discovered Muse model before starting a session.")
        if is_home_cwd(self._cwd):
            raise MuseDriverSpawnError("Muse sessions cannot start in your home folder. Choose a project directory.")
        try:
            binary = find_muse_binary()
        except MuseBinaryNotFound as exc:
            raise MuseDriverSpawnError(str(exc)) from exc
        cmd = [str(binary.path), *serve_args(self._model, self._permission_mode)]
        group_token = new_group_token()
        spawn_env = dict(scrubbed_child_env(keep=MUSE_INTERACTIVE_ENV))
        spawn_env.update(self._delegation_env)
        spawn_env[CHILD_GROUP_ENV] = group_token
        try:
            self._proc = subprocess.Popen(
                cmd, cwd=self._cwd, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=spawn_env,
                bufsize=0, start_new_session=True)
        except OSError as exc:
            raise MuseDriverSpawnError("Could not start `muse serve`.") from exc
        self._child_group_token = group_token
        is_real_proc = is_real_subprocess(self._proc)
        try:
            self._child_identity = register_child(
                self._proc.pid,
                pgid=self._proc.pid,
                own_group=True,
                provider="muse",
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
            raise MuseDriverSpawnError(
                f"Could not record Muse child process for crash recovery: {exc}"
            ) from exc
        self._stopped = False
        self._accepting_input = False
        threading.Thread(target=self._read_stderr, daemon=True, name="muse-stderr").start()
        threading.Thread(target=self._read_stdout, daemon=True, name="muse-stdout").start()
        from helios import __version__ as helios_version

        if not self._send("initialize", {
                "clientInfo": {"name": CLIENT_NAME, "version": helios_version},
                "capabilities": {"experimentalApi": True,
                                 "requestedCapabilities": ["sessionMcp"]}}):
            self.stop(interrupt=False)
            raise MuseDriverSpawnError("Could not start `muse serve`.")

    def _begin_session(self) -> None:
        approval = _APPROVAL_MODES.get(self._permission_mode, "promptUnmatched")
        profile = _PERMISSION_PROFILES.get(self._permission_mode, ":ask-me")
        extra = {}
        browser = browser_tools.server_entry(
            self._cwd, "Muse", scope=getattr(self, "_helios_browser_scope", None),
        ) if self._session_mcp else None
        if browser is not None:
            # Optional: a pane that cannot start must never block the session.
            extra["config"] = {"mcpServers": {browser_tools.MCP_SERVER_NAME: {
                "transport": "stdio", "framing": "lineDelimitedJson", "mode": "optional", **browser}}}
        if self._resume_session_id:
            self._send("session/resume", {
                "commandId": uuid7(), "sessionId": self._resume_session_id,
                "excludeItems": True, **extra})
        else:
            self._send("session/start", {
                "commandId": uuid7(), "workspaceRoot": self._cwd,
                "modelId": self._model, "approvalMode": approval,
                "permissionProfile": profile, **extra})

    def _on_session_bound(self, session: Any) -> None:
        if self._stopped or self._accounting_failed or not isinstance(session, dict):
            return
        sid = session.get("sessionId")
        if not isinstance(sid, str) or not sid or "/" in sid or "\\" in sid:
            self._protocol_failure("Muse did not report a valid native session identity.")
            return
        if self._session_id:
            if sid != self._session_id:
                self._protocol_failure("Muse changed its native session identity. The Work remains blocked.")
            return
        if self._resume_session_id and sid != self._resume_session_id:
            self._protocol_failure("Muse resumed a different session. The requested Work remains blocked.")
            return
        requested_model = self._model
        model_id = session.get("modelId")
        if isinstance(model_id, str) and model_id and model_id != self._model:
            self._model = model_id
            self._context_window = 0
            self._normalize_model_effort()
        needs_model_switch = bool(
            self._resume_session_id
            and requested_model
            and requested_model.startswith("muse-")
            and self._model
            and requested_model != self._model
        )
        workspace = session.get("workspaceRoot")
        if isinstance(workspace, str) and workspace \
                and os.path.realpath(workspace) != os.path.realpath(self._cwd):
            self._protocol_failure("Muse reported an unexpected project. The session was stopped.")
            return
        try:
            self._transcript.bind_thread(sid)
        except Exception:
            self._hold_accounting_failure("Helios could not save the Muse session identity. The session remains blocked.")
            return
        unbound, self._unbound_host_turns = self._unbound_host_turns, []
        for turn, usage in unbound:
            try:
                self._transcript.append_assistant(turn, model=self._model, result={"usage": usage})
            except Exception:
                self._hold_accounting_failure(
                    "Helios could not save the Muse continuation. This Work remains blocked.")
                return
        raw_tools = session.get("tools")
        if isinstance(raw_tools, list):
            self.init_tools = [
                str(t.get("name") if isinstance(t, dict) else t)
                for t in raw_tools
                if (isinstance(t, dict) and t.get("name")) or isinstance(t, str)
            ]
        elif not self.init_tools:
            self.init_tools = list(_TOOL_NAMES.values())
        raw_mcp = session.get("mcpServers") or session.get("mcp_servers")
        if isinstance(raw_mcp, list):
            self.init_mcp_servers = [dict(row) for row in raw_mcp if isinstance(row, dict)]
        else:
            self.init_mcp_servers = [
                {"name": s["name"], "status": "configured"}
                for s in muse_env.list_mcp_servers()
                if isinstance(s, dict) and s.get("name")
            ]
        self._session_id = sid
        self._last_activity = time.monotonic()
        self._accepting_input = True
        # A host turn may already be running; see _advance_startup.
        self._is_busy = self._streaming is not None
        desired_profile = _PERMISSION_PROFILES.get(self._permission_mode, ":ask-me")
        desired_approval = _APPROVAL_MODES.get(self._permission_mode, "promptUnmatched")
        perm_state = session.get("permissionState")
        appr_state = session.get("approvalMode")
        needs_profile_sync = bool(
            self._resume_session_id
            and isinstance(perm_state, dict)
            and perm_state.get("profileId") != desired_profile
        )
        needs_approval_sync = bool(
            self._resume_session_id
            and isinstance(appr_state, dict)
            and appr_state.get("mode") != desired_approval
        )
        self._startup_permission_sync = (
            (desired_profile if needs_profile_sync else "",
             desired_approval if needs_approval_sync else "")
            if (needs_profile_sync or needs_approval_sync)
            else None
        )
        self._startup_model = requested_model if needs_model_switch else ""
        announced_model = requested_model if needs_model_switch else self._model
        self.emit("session-started", sid, self._cwd, announced_model)
        self.emit(
            "capabilities-updated",
            {"tools": list(self.init_tools), "mcp_servers": list(self.init_mcp_servers)},
        )
        # Subscription windows are host-wide and only pushed on change, so
        # read the last observation once rather than waiting for the next one.
        self._send("usage/read")
        self._advance_startup()

    def _advance_startup(self, *, flush_queue: bool = False) -> None:
        """Apply a resumed session's owed model switch, then send the held prompt.

        Resuming can drain Muse's inbox (for example, a background command
        that ended while Helios was closed) and start a host turn before or
        after the session/resume reply. Nothing moves while such a turn or the
        model switch runs; the end of each calls this again. The prompt stays
        in ``_startup_pending_text`` until it is sent, so Stop can return it.
        """
        if self._stopped or self._accounting_failed or not self._session_id:
            return
        if self._streaming is not None or self.model_change_pending or self.permission_change_pending:
            return
        if self._startup_permission_sync is not None:
            target_profile, target_approval = self._startup_permission_sync
            self._startup_permission_sync = None

            def _after_startup_permission(ok: bool, detail: str) -> None:
                self._is_busy = self._streaming is not None
                if self._stopped or self._accounting_failed:
                    return
                if ok:
                    self._advance_startup(flush_queue=True)
                    return
                self._finish_predispatch_attempt()
                self._fence_startup_permission_refusal(detail)

            self._is_busy = False
            if self._apply_permission_sync(
                self._permission_mode,
                profile_id=target_profile,
                approval_mode=target_approval,
                callback=_after_startup_permission,
            ) and self._startup_pending_text is not None:
                self._is_busy = True
            return
        if self._startup_model:
            model, self._startup_model = self._startup_model, ""

            def _after_startup_model(ok: bool, detail: str) -> None:
                self._is_busy = self._streaming is not None
                if self._stopped or self._accounting_failed:
                    return
                if ok:
                    self._advance_startup(flush_queue=True)
                    return
                self._finish_predispatch_attempt()
                self._fence_startup_model_refusal(model, detail)

            self._is_busy = False
            if self.set_model(model, _after_startup_model) \
                    and self._startup_pending_text is not None:
                self._is_busy = True
            return
        pending, self._startup_pending_text = self._startup_pending_text, None
        self._is_busy = False
        if pending is not None:
            self.send_user_text(pending, _reuse_execution_attempt=True)
        elif flush_queue:
            self._flush_user_queue()

    def _fence_startup_model_refusal(self, requested_model: str, detail: str) -> None:
        sfx = f": {detail}" if detail else "."
        msg = f"Muse refused model {requested_model}{sfx}"
        self._helios_requested_model = self._model
        self._model_change_fenced_reason = msg
        self.end_input()
        self.emit("error", msg)

    def _fence_startup_permission_refusal(self, detail: str) -> None:
        sfx = f": {detail}" if detail else "."
        msg = f"Muse refused permission mode {self._permission_mode}{sfx}"
        self._permission_change_fenced_reason = msg
        self.end_input()
        self.emit("error", msg)

    def _return_held_prompt(self) -> bool:
        """Settle the unsent startup prompt so the window can restore it."""
        if self._finish_predispatch_attempt():
            return True
        self._hold_accounting_failure(
            "Helios could not restore the unsent Muse prompt. This Work remains blocked.")
        return False

    # ── sending ─────────────────────────────────────────────────────────────

    def send_user_text(
        self,
        text: str,
        *,
        _reuse_execution_attempt: bool = False,
    ) -> MessageDelivery:
        refuse = partial(self._refuse, reserved=_reuse_execution_attempt)
        if not self.is_running or self._stopped:
            return refuse("Muse process is not running. Sign in with `muse login` in a terminal.")
        if self._accounting_failed:
            return refuse("Helios could not verify Muse accounting. New Work remains blocked.")
        if getattr(self, "_model_change_fenced_reason", ""):
            return refuse(self._model_change_fenced_reason)
        if getattr(self, "_permission_change_fenced_reason", ""):
            return refuse(self._permission_change_fenced_reason)
        if self.model_change_pending:
            return refuse("Muse is still applying the selected model.")
        if self.permission_change_pending:
            return refuse("Muse is still applying the selected permissions.")
        if self.is_busy and (self._startup_pending_text is None or self._session_id):
            return refuse("Muse is still processing the current turn.")
        if not self._session_id:
            if self._startup_pending_text is not None:
                return refuse("Muse is still preparing this session.")
            reason = self._execution_block_reason()
            if reason:
                return refuse(reason)
            try:
                self._prepare_prompt_context(text)
            except RequiredPromptContextError as exc:
                return refuse(exc.user_message)
            admission_error = self._begin_execution_attempt(
                reuse_existing=_reuse_execution_attempt)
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
            prepared = self._prepare_prompt_context(text)
        except RequiredPromptContextError as exc:
            return refuse(exc.user_message)
        reason = self._begin_execution_attempt(reuse_existing=_reuse_execution_attempt)
        if reason:
            return refuse(reason)
        command_id = uuid7()
        if not self._record_execution_dispatch(ExecutionDispatchEvidence(
                wire_prompt_text=prepared.text, provider_request_key=self.execution_attempt_id,
                native_binding_id=self._confirmed_execution_native_id() or self._session_id,
                pending_capsule=(
                    prepared.pending_capsule.to_record()
                    if prepared.pending_capsule is not None
                    else None
                ))):
            return self._refuse(
                "Helios could not persist the Muse dispatch. The message was not sent.", reserved=True)
        self._is_busy = True
        self._accepted = False
        self._accepted_turn_id = ""
        self._root_turn_id = ""
        self._pending_text = text
        self._prepared_prompt = prepared
        self._streaming = StreamingAssistant(model=self._model)
        self._blocks = {}
        self._summary_part = {}
        self._tool_outputs = {}
        self._tool_images = {}
        self._agents = {
            k: v for k, v in self._agents.items()
            if v.get("status") in ("starting", "working")
        }
        self._sync_background_tasks()
        self._turn_usage = {}
        params: dict[str, Any] = {
            "commandId": command_id,
            "sessionId": self._session_id,
            "input": [
                {"type": "text", "text": prepared.text},
                *muse_inputs(text, carryover=prepared.carryover_images),
            ],
        }
        if self._effort:
            params["reasoningEffort"] = self._effort
        if not self._send("turn/start", params):
            self.end_input()
            self.emit("error", "Muse delivery is uncertain. This Work remains blocked until provider-backed recovery confirms the outcome.")
            return MessageDelivery("uncertain")
        self._last_activity = time.monotonic()
        # The turn/start ack (turnId) is native acceptance evidence; the
        # provisional bubble is released only then, never on the pipe write.
        return MessageDelivery("accepted")

    def _accept_prompt(self, native_turn_id: str) -> bool:
        if self._accounting_failed:
            return False
        if self._accepted or not self.execution_attempt_id:
            return self._accepted
        if not self._session_id or not self._record_execution_acceptance(
                ExecutionAcceptanceEvidence(
                    accepted_turn_id=native_turn_id,
                    provider_request_key=self.execution_attempt_id,
                    native_binding_id=self._session_id)):
            self._hold_accounting_failure("Helios could not record Muse acceptance. This Work remains blocked.")
            return False
        try:
            self._transcript.note_user_text(self._pending_text)
        except Exception:
            self._hold_accounting_failure("Helios could not save the accepted Muse prompt. This Work remains blocked.")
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

    def _emit_context_usage(self, params: Any) -> None:
        """``session/contextUsage`` is MSP's counted-once window occupancy.

        ``windowTokens`` is absent when the host's basis has no limit; the
        catalog's discovered size is then the best honest denominator.
        """
        if not isinstance(params, dict):
            return
        used = params.get("usedTokens")
        if not isinstance(used, int) or isinstance(used, bool) or used < 0:
            return
        window = params.get("windowTokens")
        if not isinstance(window, int) or isinstance(window, bool) or window <= 0:
            window = self._context_window or model_catalog.context_window_for(self._model)
        self._context_used = used
        self._context_window = window
        self.emit("usage-updated", used, window)

    def _emit_subscription_usage(self, usage: Any) -> None:
        for row in muse_rate_limit_rows(usage):
            self.emit("rate-limit-updated", row)

    # ── inbound dispatch ────────────────────────────────────────────────────

    def _dispatch_message(self, msg: dict[str, Any]) -> bool:
        if not isinstance(msg, dict):
            return False
        self._last_activity = time.monotonic()
        # Server-initiated request (must answer): receipt first, decide later.
        if "method" in msg and "id" in msg:
            self._respond(msg["id"], {})
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if msg["method"] == "approval/request":
                self._on_approval_requested(params)
            elif msg["method"] == "userInput/request":
                self._on_user_input_requested(params)
            return False
        # Result / error for one of our requests.
        if "id" in msg and ("result" in msg or "error" in msg):
            method = self._pending_rpc.pop(msg["id"], "")
            decision = self._decisions.pop(msg["id"], None)
            input_token = self._input_commands.pop(msg["id"], "")
            if input_token:
                self._on_input_command_result(input_token, msg)
                return False
            change = self._model_changes.pop(msg["id"], None)
            if change is not None:
                model, callback = change
                result = msg.get("result")
                if isinstance(result, dict) and result.get("status") == "accepted":
                    self._model = model
                    self._context_window = 0
                    self._model_change_fenced_reason = ""
                    self._normalize_model_effort()
                    self._notify(callback, True)
                else:
                    detail, _ = scrub_sensitive(str(
                        (msg.get("error") or {}).get("message") or "Muse refused the model"))
                    self._notify(callback, False, detail[:200])
                return False
            perm_change = self._permission_changes.pop(msg["id"], None)
            if perm_change is not None:
                result = msg.get("result")
                callback = perm_change["callback"]
                if "error" not in msg and isinstance(result, dict) and result.get("status") == "accepted":
                    next_approval = perm_change["next_approval"]
                    if next_approval:
                        if self._send("session/setApprovalMode", {
                                "sessionId": self._session_id, "commandId": uuid7(),
                                "mode": next_approval}):
                            self._permission_changes[self._rpc_seq] = {
                                "mode": perm_change["mode"],
                                "next_approval": "",
                                "callback": callback,
                                "mutated": True,
                            }
                        else:
                            self._execution_restart_required = True
                            self._notify(callback, False, "Muse is not accepting input")
                    else:
                        self._permission_mode = perm_change["mode"]
                        self._permission_change_fenced_reason = ""
                        self._notify(callback, True)
                else:
                    if perm_change["mutated"]:
                        self._execution_restart_required = True
                    detail, _ = scrub_sensitive(str(
                        (msg.get("error") or {}).get("message") or "Muse refused the permission mode"))
                    self._notify(callback, False, detail[:200])
                return False
            if "error" in msg:
                detail, _ = scrub_sensitive(
                    str((msg.get("error") or {}).get("message") or "request failed"))
                if method in ("initialize", "session/start", "session/resume"):
                    self._protocol_failure(f"Muse refused to start: {detail[:400]}")
                elif method == "usage/read":
                    pass  # optional telemetry; an older host simply has none
                elif method == "turn/interrupt":
                    # A refused interrupt (e.g. the turn just finished) is
                    # settled by the turn's own terminal; surfacing it would
                    # make every Stop look like an error.
                    _log.warning("Muse refused turn interrupt: %s", detail[:400])
                elif method == "turn/start" and self.execution_attempt_id:
                    self.emit("error", f"Muse refused the turn: {detail[:400]}")
                    self._finish_turn("failed", error_text=detail[:400])
                elif decision:
                    self.emit("error", f"Muse did not take the answer: {detail[:400]}")
                    self._ask_again(*decision)
                elif method:
                    self.emit("error", detail[:400])
                return False
            result = msg.get("result")
            if method == "initialize":
                granted = result.get("grantedCapabilities") if isinstance(result, dict) else None
                self._session_mcp = isinstance(granted, list) and "sessionMcp" in granted
                self._send("initialized", None, notify=True)
                self._begin_session()
            elif method in ("session/start", "session/resume"):
                session = result.get("session") if isinstance(result, dict) else None
                self._on_session_bound(session)
            elif method == "usage/read" and isinstance(result, dict):
                self._emit_subscription_usage(result.get("usage"))
            elif method == "turn/start" and isinstance(result, dict):
                turn_id = result.get("turnId")
                if isinstance(turn_id, str) and turn_id:
                    self._root_turn_id = turn_id
                    self._accept_prompt(turn_id)
            return False
        method = msg.get("method")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if method == "turn/started":
            turn_id = params.get("turnId")
            if isinstance(turn_id, str) and turn_id:
                self._root_turn_id = turn_id
                if self.execution_attempt_id and self._execution_dispatch_recorded:
                    self._accept_prompt(turn_id)
                elif self._streaming is None:
                    # Host-initiated continuation turn: a background workflow,
                    # subagent, or monitor finished and woke the session. An
                    # attempt whose prompt was never dispatched (held for
                    # startup or a model switch) is not accepted by it.
                    self._is_busy = True
                    self._accepted = False
                    self._accepted_turn_id = ""
                    self._turn_usage = {}
                    self._streaming = StreamingAssistant(model=self._model)
                    self._blocks = {}
                    self._summary_part = {}
                    self._tool_outputs = {}
                    self._tool_images = {}
                    self._agents = {
                        k: v for k, v in self._agents.items()
                        if v.get("status") in ("starting", "working")
                    }
                    self._sync_background_tasks()
                self.emit("turn-status-updated",
                          {"turnId": turn_id, "status": "inProgress"})
                if self._agents:
                    self.emit("agents-updated", copy.deepcopy(self._agents))
        elif method == "turn/foregroundCompleted":
            for entry in self._open_tool_calls.values():
                entry["background"] = True
            self._sync_background_tasks()
        elif method == "session/goalChanged":
            goal = params.get("goal")
            self.emit("native-goal-updated", {
                "goal": goal if isinstance(goal, dict) else None,
                "cleared": goal is None,
            })
        elif method in ("item/started", "item/updated", "item/completed"):
            item = params.get("item")
            if isinstance(item, dict):
                self._on_item(item, terminal=method == "item/completed")
        elif method == "item/delta":
            self._on_delta(params)
        elif method == "session/tokenUsage":
            usage = params.get("usage") if isinstance(params.get("usage"), dict) else {}
            for key, value in usage.items():
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    self._turn_usage[key] = self._turn_usage.get(key, 0) + value
                    # Keep the latest step separately: its input is the
                    # resident context, while the sum above is turn spend.
                    self._last_step_usage[key] = value
        elif method == "usage/changed":
            self._emit_subscription_usage(params)
        elif method == "session/contextUsage":
            self._emit_context_usage(params)
        elif method == "session/todoListChanged":
            todos = params.get("todos") or params.get("items") or params.get("todoList")
            if isinstance(todos, list):
                self.emit("plan-updated", {"source": "turn", "plan": todos})
        elif method == "approval/requested":
            self._on_approval_requested(params)
        elif method == "approval/updated":
            self._on_approval_updated(params)
        elif method == "approval/resolved" and params.get("sessionId") == self._session_id:
            token = str(params.get("approvalId") or "")
            self._answered_approvals.pop(token, None)
            if self._pending_approvals.pop(token, None) is not None:
                self.emit("interaction-resolved", token)
        elif method == "userInput/requested":
            self._on_user_input_requested(params)
        elif method == "userInput/settled" and params.get("sessionId") == self._session_id:
            token = str(params.get("userInputId") or "")
            self._pending_inputs.pop(token, None)
            self._clear_input_presentations(token)
        elif method == "turn/completed":
            turn_id = params.get("turnId")
            if turn_id and self._root_turn_id and turn_id != self._root_turn_id:
                return False  # a late terminal must not finish a newer continuation
            terminal = str(params.get("terminal") or "")
            usage = params.get("usage") if isinstance(params.get("usage"), dict) else {}
            for key, value in usage.items():
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    self._turn_usage[key] = value
            error = params.get("error")
            detail = ""
            if isinstance(error, dict):
                detail, _ = scrub_sensitive(str(error.get("message") or error))
            self._finish_turn(terminal, error_text=detail[:2000])
        return False

    # ── items → streaming blocks, tool cards, agent dock ────────────────────

    def _block_for(self, item_id: str, block_type: str) -> Block | None:
        if self._streaming is None:
            return None
        block = self._blocks.get(item_id)
        if block is None:
            block = Block(type=block_type)
            self._blocks[item_id] = block
            self._streaming.blocks.append(block)
        return block

    def _on_item(self, item: dict, *, terminal: bool) -> None:
        kind = str(item.get("kind") or "")
        item_id = str(item.get("itemId") or "")
        if not item_id or kind in ("userMessage", "reminderChild"):
            return  # own echo; housekeeping children are not delegated work
        status = str(item.get("status") or "")
        if kind in ("subagent", "workflow"):
            # Background workflows and subagents retain the turnId of the turn
            # that launched them; update their lifecycle across turns.
            self._on_agent_item(item, kind=kind, status=status, terminal=terminal)
            self._sync_background_tasks()
            return
        if kind == "toolCall":
            self._track_tool_call_lifecycle(item, status=status, terminal=terminal)
        if self._session_id and item.get("turnId") and self._root_turn_id \
                and item.get("turnId") != self._root_turn_id:
            return  # stale-turn item; never paint it into the live turn
        if kind == "agentMessage":
            block = self._block_for(item_id, "text")
            if block is not None:
                if isinstance(item.get("text"), str) and (terminal or item["text"]):
                    block.text = item["text"]
                self.emit("assistant-streaming", self._streaming)
        elif kind == "reasoning":
            block = self._block_for(item_id, "reasoning_summary")
            if block is not None:
                summary = item.get("summary")
                parts = [str(p) for p in summary if p] if isinstance(summary, list) else []
                raw = item.get("text")
                text = "\n\n".join(parts) or (raw if isinstance(raw, str) else "")
                # item/started and item/updated re-send an empty summary while
                # the parts stream as deltas; never wipe what already arrived.
                if text:
                    block.text = text
                self.emit("assistant-streaming", self._streaming)
        elif kind == "toolCall":
            block = self._block_for(item_id, "tool_use")
            if block is not None:
                raw_name = str(item.get("tool") or "")
                display, parsed = _normalize_tool(raw_name, _parse_args(item.get("args")))
                block.tool_use_name = display
                block.tool_use_id = str(item.get("callId") or item_id)
                block.tool_use_input_json = json.dumps(parsed)
                output = item.get("visibleOutput")
                if isinstance(output, str) and output:
                    self._tool_outputs[block.tool_use_id] = output
                images = images_in([item.get(k) for k in ("result", "output", "content")])
                if images:  # e.g. a browser screenshot returned over MCP
                    self._tool_images[block.tool_use_id] = images
                self.emit("assistant-streaming", self._streaming)
                if item.get("statusLine"):
                    self.emit("activity-updated", {
                        "category": "tool-progress", "tool": display,
                        "message": str(item.get("statusLine"))})
        elif kind == "compaction":
            if terminal:
                self.emit("context-compacted", {
                    "tokensBefore": item.get("tokensBefore"),
                    "tokensAfter": item.get("tokensAfter")})
        elif kind in ("userShell", "webSearch", "hookRun", "sideChat"):
            text = item.get("visibleOutput") or item.get("fallbackText") or ""
            self.emit("activity-updated", {
                "category": "tool-progress", "tool": kind,
                "message": str(text)[:500]})
        else:  # unknown kind: render generically, never drop silently
            fallback = item.get("fallbackText")
            if isinstance(fallback, str) and fallback:
                self.emit("activity-updated", {
                    "category": "tool-progress", "tool": kind,
                    "message": fallback[:500]})

    def _on_agent_item(self, item: dict, *, kind: str, status: str, terminal: bool) -> None:
        item_id, control = str(item.get("itemId") or ""), item.get("controlStatus")
        while f"{item_id}+" in self._agents:
            item_id += "+"
        if control == "running" and self._agents.get(item_id, {}).get("status") == "complete":
            item_id += "+"  # the parent gave an agent that had answered more work: a new row
        if terminal or status not in ("", "inProgress"):
            mapped = {"completed": "complete", "failed": "error",
                      "cancelled": "stopped", "rejected": "error",
                      "timedOut": "error"}.get(status, status or "complete")
        elif control in ("resultReady", "closing", "closed"):
            mapped = "complete"  # it has answered, and Muse keeps the item open for more work
        elif item_id in self._agents:
            mapped = "working"  # an update after first sight is observed output
        else:
            mapped = "starting"  # delegation proven; nothing observed yet
        message = (item.get("failureReason") or item.get("objective")
                   or item.get("message") or item.get("fallbackText") or "")
        previous = self._agents.get(item_id, {})
        self._agents[item_id] = {
            "status": mapped,
            "name": str(item.get("role") or item.get("agentPath") or kind),
            "role": str(item.get("role") or kind),
            "message": str(message)[:500],
            "tool": kind,
            "task_id": str(item.get("subagentId") or item.get("workflowRunId")
                           or previous.get("task_id") or item_id),
        }
        if kind == "subagent" and (item.get("subagentId") or previous.get("takes_messages")):
            self._agents[item_id]["takes_messages"] = True
        children = item.get("children")
        if kind == "workflow" and isinstance(children, list):
            for child in children:
                if not isinstance(child, dict):
                    continue
                child_id = f"{item_id}:{child.get('childId')}:{child.get('attempt')}"
                child_status = str(child.get("terminal") or child.get("status") or "")
                if child.get("failureKind") and child_status == "completed":
                    child_status = "failed"
                self._agents[child_id] = {
                    "status": {"completed": "complete", "failed": "error",
                               "cancelled": "stopped"}.get(child_status, child_status or "working"),
                    "name": str(child.get("label") or child.get("childId") or "workflow child"),
                    "role": str(child.get("phase") or "workflow"),
                    "message": str(child.get("failureReason") or "")[:500],
                    "tool": "workflow",
                    "task_id": child_id,
                }
        self.emit("agents-updated", copy.deepcopy(self._agents))

    def _on_delta(self, params: dict) -> None:
        item_id = str(params.get("itemId") or "")
        delta = params.get("delta")
        if not item_id or not isinstance(delta, str) or self._streaming is None:
            return
        field = str(params.get("field") or "text")
        block = self._blocks.get(item_id)
        if block is None:
            block = self._block_for(item_id, "reasoning_summary" if field.startswith("summary") else "text")
            if block is None:
                return
        if field.startswith("summary"):
            # `summary.n`: a new index starts a new part.
            if block.text and self._summary_part.get(item_id, field) != field:
                block.text += "\n\n"
            self._summary_part[item_id] = field
            block.text += delta
        elif field == "text":
            block.text += delta
        elif field in ("args", "input", "tool_use_input_json"):
            block.tool_use_input_json += delta
        elif field in ("output", "visibleOutput"):
            key = block.tool_use_id or item_id
            self._tool_outputs[key] = self._tool_outputs.get(key, "") + delta
            return
        else:
            return
        self.emit("assistant-streaming", self._streaming)

    # ── approvals + user input (existing question dialog) ───────────────────

    def _on_approval_requested(self, params: dict, words: str = "", *, again: bool = False) -> None:
        approval_id = str(params.get("approvalId") or "")
        if not approval_id or approval_id in self._pending_approvals or approval_id in self._answered_approvals:
            return
        choices = _approval_choices(params)
        self._pending_approvals[approval_id] = params
        if not again and params.get("toolName") == browser_tools.REPORT_TOOL and ALLOW_ONCE in choices:
            self.answer_question(approval_id, ALLOW_ONCE)
            return
        if self._permission_mode in {"plan", "dontAsk"} and choices[DENY]:
            self.answer_question(approval_id, None)
            return
        payload = self._approval_payload(params, choices)
        self.emit("question-asked", {**payload, "feedbackText": words}, approval_id)

    def _on_approval_updated(self, params: dict) -> None:
        """Answer or ask about the next part of a compound command.

        The dialog showed the whole command, so *Allow once* holds for every part.
        A wider answer covers one part, and the next part is a new question.
        """
        approval_id = str(params.get("approvalId") or "")
        request, choice = self._answered_approvals.get(approval_id) or (
            self._pending_approvals.get(approval_id), {})
        if not request or params.get("currentRequirementId") in (None, request.get("currentRequirementId")):
            return
        following = {**request, **{key: params[key] for key in (
            "availableChoices", "currentRequirementId", "subject") if key in params}}
        if (choice and choice is _approval_choices(request).get(ALLOW_ONCE)
                and ALLOW_ONCE in _approval_choices(following)
                and _action_shown(request) == _action_shown(following)):
            self._pending_approvals[approval_id] = following
            self.answer_question(approval_id, ALLOW_ONCE)
        else:
            self._show_again(approval_id, following)

    def _show_again(self, approval_id: str, params: dict, words: str = "") -> None:
        """A new dialog. An open one goes, because its buttons no longer apply."""
        self._pending_approvals.pop(approval_id, None)
        self._answered_approvals.pop(approval_id, None)
        self.emit("interaction-resolved", approval_id)  # the window shows an id only once
        self._on_approval_requested(params, words, again=True)

    def _ask_again(self, approval_id: str, params: dict, words: str) -> None:
        """Muse refused an answer, so it still waits, unless it has moved on since."""
        answered, _choice = self._answered_approvals.get(approval_id, ({}, {}))
        if answered is params and self._permission_mode not in {"plan", "dontAsk"}:
            self._show_again(approval_id, params, words)

    def _approval_payload(self, params: dict, choices: dict[str, dict]) -> dict:
        tool, arguments = _normalize_tool(str(params.get("toolName") or ""), _parse_args(params.get("rawArgs")))
        subject = params.get("subject") if isinstance(params.get("subject"), dict) else {}
        if subject.get("kind") == "shell" and subject.get("command"):
            arguments = {**arguments, "command": str(subject["command"])}  # what Muse asks about
        target = str(subject.get("host") or subject.get("target") or "")
        workdir = str(arguments.get("workdir") or "")  # moves this one call; a `cd` never lasts
        origin = params.get("subagentOrigin")
        child = str(origin.get("subagentId") or "") if isinstance(origin, dict) else ""
        asker = next((row.get("name") for row in self._agents.values() if child and row.get("task_id") == child), child)
        open_parts = sum((part.get("resolution") or {}).get("kind") == "unresolved" for part in _command_parts(params))
        return approval_payload(
            "Muse", tool, arguments, choices,
            cwd=os.path.join(self._cwd, workdir) if workdir else self._cwd,
            action=f"connect to {target}" if target and subject.get("kind") == "network" else "",
            notes=(f"Asked by subagent: {asker}." if asker else "",
                   "Writes to a file that Muse protects." if params.get("protectedWrite") else "",
                   _part_note(params)),
            scope="\n".join(filter(None, (_scope_text(label, choice, open_parts) for label, choice in choices.items()))),
            takes_words=choices[DENY].get("acceptsFeedback") is True,
        )

    def _on_user_input_requested(self, params: dict) -> None:
        user_input_id = str(params.get("userInputId") or "")
        if not user_input_id or user_input_id in self._pending_inputs:
            return
        self._pending_inputs[user_input_id] = params
        self._present_user_input(user_input_id)

    def _clear_input_presentations(self, token: str) -> None:
        resolved = []
        for presentation, native in list(self._input_presentations.items()):
            if native == token:
                del self._input_presentations[presentation]
                resolved.append(presentation)
        # Invalidate callbacks before closing a dialog: close can synchronously
        # invoke its dismiss handler. Retries use presentation IDs, not the
        # native prompt ID, so resolve the exact surface the window knows.
        for presentation in resolved:
            self.emit("interaction-resolved", presentation)

    def _present_user_input(self, token: str, *, caption: str = "", retry: bool = False) -> None:
        prompt = self._pending_inputs.get(token)
        if prompt is None:
            return
        self._clear_input_presentations(token)
        # The window deduplicates presentation IDs and fences late callbacks
        # by that ID. A retry is a new presentation of the SAME native prompt.
        presentation = uuid7() if retry else token
        self._input_presentations[presentation] = token
        self.emit("question-asked", question_payload(prompt, caption=caption), presentation)

    def _on_input_command_result(self, token: str, message: dict) -> None:
        prompt = self._pending_inputs.get(token)
        if prompt is None:
            return  # a terminal turn already settled this prompt
        error = message.get("error")
        if isinstance(error, dict):
            detail, _ = scrub_sensitive(str(error.get("message") or "Muse refused the answer."))
            self.emit("error", detail[:400])
            if error.get("code") in (-32057, -32602):
                # A definite validation rejection leaves the native question
                # open. Re-present it for a new answer, never auto-resubmit.
                self._present_user_input(token, retry=True,
                    caption=f"Muse did not accept the answer. {detail[:400]}")
            return
        result = message.get("result")
        if isinstance(result, dict) and result.get("status") == "accepted":
            self._pending_inputs.pop(token, None)
            self._clear_input_presentations(token)
        else:
            self.emit("error", "Muse did not confirm the answer; the question remains pending.")

    def answer_question(self, token: str, answer: Any) -> None:
        """Route a dialog answer over MSP, retaining questions until settled.

        Unknown approval choices deny; invalid user answers remain answerable.
        """
        approval = self._pending_approvals.pop(token, None)
        if approval is not None:
            choices = _approval_choices(approval)
            words = answer.strip() if isinstance(answer, str) else ""
            chosen = choices.get(words) or choices[DENY]
            if words in choices or chosen.get("acceptsFeedback") is not True:
                words = ""
            if chosen:
                self._answered_approvals[token] = (approval, chosen)
                sent = self._send("approval/decide", {
                    "commandId": uuid7(), "sessionId": self._session_id,
                    "approvalId": token, "choiceId": str(chosen.get("choiceId") or ""),
                    "requirementId": approval.get("currentRequirementId"),
                    **({"feedback": words} if words else {})})
                if sent:
                    self._decisions[self._rpc_seq] = (token, approval, words)
            return
        token = self._input_presentations.pop(token, "")
        prompt = self._pending_inputs.get(token)
        if prompt is None or token in self._input_commands.values():
            return
        try:
            answers = _translate_answers(prompt, answer)
        except ValueError as exc:
            self._present_user_input(token, caption=str(exc), retry=True)
            return
        if answers is None:
            sent = self._send("userInput/cancel", {
                "commandId": uuid7(), "sessionId": self._session_id,
                "userInputId": token, "reason": "Dismissed in Helios."})
        else:
            sent = self._send("userInput/answer", {
                "commandId": uuid7(), "sessionId": self._session_id,
                "userInputId": token, "answers": answers})
        if sent:
            self._input_commands[self._rpc_seq] = token
        else:
            self.emit("error", "Muse answer delivery is uncertain; the pending question was retained.")

    # ── turn terminal ───────────────────────────────────────────────────────

    def _finish_turn(self, terminal: str, *, error_text: str = "") -> None:
        # A prompt still held for startup has not been sent, so a turn ending
        # now is the host's, not that prompt's.
        startup_held = self._startup_pending_text is not None
        if startup_held and self._streaming is None:
            return  # no host turn was seen; nothing of the held prompt's ended
        has_user_attempt = (
            bool(self.execution_attempt_id) and self._execution_dispatch_recorded
        )
        stop_requested = bool(self._interrupt_requested_turn)
        if not has_user_attempt and self._streaming is None and not self._is_busy:
            return
        if has_user_attempt and not self._accept_prompt(
                self._accepted_turn_id or self._root_turn_id):
            return
        subtype = {"completed": "success", "cancelled": "aborted"}.get(terminal, "error")
        # Compute the receipt usage BEFORE writing the mirror: the mirror's
        # assistant record is where a restored session's context fill is
        # read from after a restart, and Codex/OpenRouter already store
        # theirs there. Without it the meter sat at 0 until the next turn.
        usage = self._turn_usage
        receipt_usage = {}
        for source, target in (("inputTokens", "input_tokens"),
                               ("outputTokens", "output_tokens"),
                               ("reasoningTokens", "reasoning_output_tokens"),
                               ("cacheReadTokens", "cache_read_input_tokens"),
                               ("cachedTokens", "cache_read_input_tokens")):
            value = usage.get(source)
            if isinstance(value, int) and value >= 0 and target not in receipt_usage:
                receipt_usage[target] = value
        # The mirror's usage is read back as resident context, so it must
        # hold occupancy, not turn spend: summing every step's full-context
        # input (and adding cache reads that input already includes) showed
        # e.g. 19.1M against a 1M window. Prefer Muse's counted-once
        # contextUsage; fall back to the last step, whose input likewise
        # already includes its cached prefix, so no cache term is added.
        resident_usage = receipt_usage
        if self._context_used > 0:
            resident_usage = {"input_tokens": self._context_used}
        elif self._last_step_usage.get("inputTokens", 0) > 0:
            resident_usage = {"input_tokens": self._last_step_usage["inputTokens"]}
            if self._last_step_usage.get("outputTokens", 0) > 0:
                resident_usage["output_tokens"] = self._last_step_usage["outputTokens"]
        appended_turn = False
        if self._streaming is not None:
            turn = self._streaming.to_turn()
            for tool_use in turn.tool_uses:
                output = self._tool_outputs.get(tool_use.id)
                images = self._tool_images.get(tool_use.id, [])
                if output or images:
                    turn.tool_results.append(ToolResult(
                        tool_use_id=tool_use.id, content=output or "",
                        is_error=subtype == "error", images=images))
            if turn.content or turn.tool_uses:
                if has_user_attempt and not self._record_execution_contribution(turn):
                    self._hold_accounting_failure(
                        "Helios could not save the Muse response. This Work remains blocked.")
                    return
                try:
                    if self._session_id:
                        self._transcript.append_assistant(
                            turn, model=self._model, result={"usage": resident_usage}
                        )
                    else:
                        # The mirror has no file until session/resume binds it.
                        self._unbound_host_turns.append((turn, resident_usage))
                except Exception:
                    if has_user_attempt:
                        self._hold_accounting_failure(
                            "Helios could not save the Muse transcript. This Work remains blocked.")
                        return
                    self._hold_accounting_failure(
                        "Helios could not save the Muse continuation. This Work remains blocked.")
                    return
                self.emit("turn-appended", turn)
                appended_turn = True
        receipt_status = {"success": "completed", "aborted": "aborted",
                          "error": "failed"}[subtype]
        if has_user_attempt and not self._finish_execution_with_evidence(ExecutionTerminalEvidence(
                evidence_type="provider_terminal", status=receipt_status,
                reason_code=f"provider_result.{subtype}",
                provider_status=terminal or subtype,
                request_id=self.execution_attempt_id,
                turn_id=self._accepted_turn_id, native_id=self._session_id,
                usage=receipt_usage, queue_disposition="released")):
            self._hold_accounting_failure(
                "Helios could not finish the Muse execution receipt. This Work remains blocked.")
            return
        send_held = (
            startup_held and subtype == "success" and not stop_requested and not error_text
        )
        if startup_held and not send_held and not self._stopped:
            # Stop was pressed, or the host turn failed: the held prompt is not
            # sent. Settle it now so that the error below finds the driver
            # idle and the window returns the prompt to the composer.
            if not self._return_held_prompt():
                return
        if subtype == "success":
            for entry in self._open_tool_calls.values():
                entry["background"] = True
        else:
            for item_id in [k for k, v in self._open_tool_calls.items() if not v.get("background")]:
                del self._open_tool_calls[item_id]
        self._sync_background_tasks()
        self._is_busy = False
        self._interrupt_requested_turn = ""
        self._accepted = False
        self._accepted_turn_id = ""
        self._turn_usage = {}
        self._last_step_usage = {}
        self._pending_inputs.clear()
        self._input_commands.clear()
        approvals = list(self._pending_approvals)
        self._pending_approvals.clear()
        self._answered_approvals.clear()
        self._decisions.clear()
        for token in approvals:
            self.emit("interaction-resolved", token)
        for token in list(set(self._input_presentations.values())):
            self._clear_input_presentations(token)
        self._streaming = None
        self._blocks = {}
        self._summary_part = {}
        self._tool_outputs = {}
        self._tool_images = {}
        self._last_activity = time.monotonic()
        result: dict[str, Any] = {
            "subtype": subtype,
            "usage": resident_usage,
            "turn_usage": receipt_usage,
        }
        resident_used = resident_usage.get("input_tokens", 0)
        if isinstance(resident_used, int) and resident_used > 0:
            window = self._context_window or model_catalog.context_window_for(self._model)
            self.emit("usage-updated", resident_used, window)
        if not has_user_attempt and not appended_turn:
            result["origin"] = {"kind": "task-notification"}
        if error_text:
            result["error"] = error_text
            self.emit("error", error_text[:2000])
        self.emit("turn-status-updated",
                  {"turnId": self._root_turn_id, "status": terminal or subtype})
        self.emit("result", result)
        if startup_held and not self._stopped and not self._accounting_failed:
            # The host turn that resume started is over. The held prompt goes
            # next, ahead of anything queued after it; before the session binds
            # it keeps waiting for session/resume.
            if not send_held and not error_text:
                self.emit("error", _HELD_PROMPT_STOPPED if stop_requested
                          else _HELD_PROMPT_HOST_FAILED)
            if self._session_id:
                self._advance_startup()  # also applies an owed model switch
            elif send_held:
                self._is_busy = True
            return
        if (self._startup_permission_sync is not None or self._startup_model) \
                and not self._stopped and not self._accounting_failed:
            # A permission or model switch owed since resume waited for this host turn.
            self._advance_startup()
            return
        if subtype in ("success", "aborted") and not self._stopped:
            self._flush_user_queue()

    # ── stop / exit / accounting ────────────────────────────────────────────

    def _hold_accounting_failure(self, message: str) -> None:
        self._accounting_failed = True
        self._accepting_input = False
        self._finish_predispatch_attempt()
        self.emit("error", message)

    def _protocol_failure(self, message: str) -> None:
        self._finish_predispatch_attempt()
        self.emit("error", message)
        self.stop(interrupt=False)

    def stop(self, *, interrupt: bool = True) -> None:
        if interrupt and self._session_id and self._startup_pending_text is not None \
                and self._streaming is None and not self._stopped:
            # The held prompt waits for the requested model and no turn runs:
            # return the prompt and let the switch finish.
            if self._return_held_prompt():
                self.emit("error", _HELD_PROMPT_STOPPED)
            return
        if interrupt and self._is_busy and self._session_id and self._root_turn_id:
            # Explicit Stop during a turn: ask Muse to cancel and let its
            # cancelled terminal finish the execution attempt (the Codex
            # pattern). Killing the serve process here races that terminal
            # and loses it, which leaves the Work blocked on an unconfirmed
            # receipt and the session unable to take another message. A
            # second Stop for the same turn escalates to the kill below.
            if self._interrupt_requested_turn != self._root_turn_id:
                self._interrupt_requested_turn = self._root_turn_id
                self._send("turn/interrupt", {
                    "commandId": uuid7(), "sessionId": self._session_id,
                    "turnId": self._root_turn_id})
                return
        self._stopped = True
        self._accepting_input = False
        self._interrupt_requested_turn = ""
        self._open_tool_calls.clear()
        self._sync_background_tasks()
        self._finish_predispatch_attempt()
        if interrupt and self._session_id and self._root_turn_id and self._is_busy:
            self._send("turn/interrupt", {
                "commandId": uuid7(), "sessionId": self._session_id,
                "turnId": self._root_turn_id})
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
            provider="muse",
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
            provider="muse",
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

    def message_agent(self, actor_id: str, text: str) -> bool:
        """Send the user's words to one running subagent. It reads them before its next step."""
        agent = self._agents.get(actor_id) or {}
        if not agent.get("takes_messages") or agent["status"] not in ("starting", "working"):
            return False
        return self._send("subagent/sendMessage", {
            "commandId": uuid7(), "sessionId": self._session_id,
            "subagentId": agent["task_id"], "body": text})

    def stop_task(self, actor_id: str) -> bool:
        """Stop one observed subagent/workflow actor, when Muse exposes it."""
        agent = self._agents.get(actor_id)
        if agent is None:
            agent = next(
                (a for a in self._agents.values() if a.get("task_id") == actor_id),
                None,
            )
        if agent is None or not self._session_id:
            return False
        if agent.get("tool") == "workflow":
            return self._send("workflow/cancel", {
                "commandId": uuid7(), "sessionId": self._session_id,
                "workflowRunId": agent.get("task_id") or actor_id})
        return self._send("subagent/stop", {
            "commandId": uuid7(), "sessionId": self._session_id,
            "subagentId": agent.get("task_id") or actor_id})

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
        self._open_tool_calls.clear()
        if self.background_task_rows:
            self.background_task_rows = []
            self.emit("background-tasks-changed", [])
        self._finish_predispatch_attempt()
        pending_perms = list(self._permission_changes.values())
        self._permission_changes.clear()
        for perm_change in pending_perms:
            self._notify(perm_change["callback"], False, "Muse exited before confirming the permission change")
        if self.execution_attempt_id:
            self.emit("error", "Muse exited without a confirmed terminal receipt. This Work remains blocked; its input will not be replayed.")
        else:
            self._is_busy = False
        if code and self._stderr and not self._stopped:
            self.emit("error", self._stderr.strip())
        self.emit("exited", code)
        return False
