"""Provider-neutral Helios instructions for non-Claude runtimes.

Codex loads AGENTS.md through its native instruction hierarchy. Claude loads
CLAUDE.md through its own hierarchy. Helios must never copy one provider's
role document into another provider's user message: doing that once sent a
GPT session into a runaway loop (2026-08-03).

The compatibility helper now adds only the small, Helios-owned presentation
policy. Codex App Server receives it as typed
``additionalContext(kind=application)`` on every turn. This preserves Codex's
built-in collaboration-mode instructions and never copies policy into the user
message. The exec and OpenRouter fallbacks retain the explicit user-message
wrapper until they gain an equivalent native channel.
"""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path

_log = logging.getLogger("helios.codex-context")


DEFAULT_MAX_CHARS = 0
# Claude receives the extra prompt as ONE argv element, and Linux caps a single
# argument at 128 KiB (MAX_ARG_STRLEN); past that every spawn fails with E2BIG.
MAX_EXTRA_SYSTEM_PROMPT_BYTES = 64 * 1024
PRESENTATION_POLICY = (
    "Helios presentation policy for this chat: During tool-using work, send at "
    "most one sentence per meaningful milestone; do not use progress updates "
    "to preview or repeat claims that belong in the final response. Keep the "
    "final response concise by default, while retaining material safety "
    "warnings, blockers, unresolved risks, and decisions the user must make. "
    "The Helios chat window natively renders inline local images (`![caption](path)`), "
    "vector illustrations (`svg`), diagrams (`mermaid`), GitHub callouts (`> [!NOTE]`), "
    "`<details>` disclosures, directory links, and structured `helios-*` cards "
    "(`helios-browser`, `helios-files`, `helios-playtest`, `helios-chart`, "
    "`helios-metrics`, `helios-steps`, `helios-tabs`, `helios-actions`, "
    "`helios-html`, `helios-card`)."
)


def load_extra_system_prompt(config_home: str | None = None) -> str:
    """Operator-supplied instructions every provider gets, or "" when none.

    Reads ``$XDG_CONFIG_HOME/helios/system-prompt.d/*.md`` (default
    ``~/.config``) in name order and joins the non-empty files with a blank
    line. This is how a site adds its own standing policy (a work tracker, a
    house style) without patching Helios. An unreadable file, or one that
    would take the total past :data:`MAX_EXTRA_SYSTEM_PROMPT_BYTES`, is skipped
    with a warning rather than failing the session.
    """

    base = Path(config_home or os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    parts = []
    size = 0
    for path in sorted((base / "helios" / "system-prompt.d").glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as e:
            _log.warning("skipping extra system prompt %s: %s", path, e)
            continue
        if not text:
            continue
        added = len(text.encode("utf-8")) + (2 if parts else 0)
        if size + added > MAX_EXTRA_SYSTEM_PROMPT_BYTES:
            _log.warning(
                "skipping extra system prompt %s: total would exceed %d bytes",
                path, MAX_EXTRA_SYSTEM_PROMPT_BYTES,
            )
            continue
        parts.append(text)
        size += added
    return "\n\n".join(parts)


# Read once per process: every provider gets the same constant string (Claude
# via --append-system-prompt, Codex via typed application context, OpenRouter
# in its system prompt), so the cached prompt prefix stays stable.
EXTRA_SYSTEM_PROMPT = load_extra_system_prompt()

END_TO_END_EXECUTION_POLICY = (
    "Execute all unblocked phases, implementations, verifications, and "
    "requested follow-through steps end-to-end in the current turn until the "
    "user's full objective is complete or genuinely blocked; never stop at a "
    "plan ('Say go'), a preliminary slice, or a self-invented checkpoint when "
    "unblocked work remains. When the session's permission mode authorizes "
    "tool execution, run CLI, git, build, test, install, and API operations "
    "directly instead of handing manual chores back to the user. Close any "
    "temporary GUI windows, dialogs, or browser tabs opened during "
    "verification before ending the turn unless the user asked to keep them "
    "open."
)
EXECUTION_PLAN_POLICY = (
    "For multi-step research, implementation, debugging, or operational work, "
    "create a concrete native execution plan before the first write or other "
    "consequential action and keep its statuses current. Use 2–8 outcome-based "
    "tasks; advance through every unblocked task within the turn; mark a task "
    "complete only after evidence; and never silently drop an unfinished task. "
    "A simple one-step answer needs no decorative plan. The execution plan "
    "does not replace the user's objective, definition of done, or acceptance "
    "checklist."
)
ASK_OR_CONTINUE_POLICY = (
    "Continue reversible, in-scope local work without asking and state material "
    "assumptions. Stop and ask the smallest focused question only when the "
    "answer would materially change acceptance criteria or architecture, "
    "authorize an unrequested external, destructive, or irreversible effect, "
    "or provide genuinely missing authority or credentials. Do not ask merely "
    "for confirmation, phase sign-off, or 'go' when the request is already "
    "clear. When a question blocks one task, keep safe independent work moving "
    "and tie the question to that blocked plan task."
)


def build_claude_system_prompt(extra: str | None = None) -> str:
    """Standing Helios execution policy plus operator system-prompt.d text."""
    site = EXTRA_SYSTEM_PROMPT if extra is None else extra
    return f"{END_TO_END_EXECUTION_POLICY}\n\n{site}" if site else END_TO_END_EXECUTION_POLICY


CODEX_DEVELOPER_INSTRUCTIONS = (
    "Follow the user request and the repository's native AGENTS.md instructions. "
    "Do not infer provider roles, tandem review, delegation, or additional scope "
    "unless the accepted Work context or user request explicitly requires it. "
    + PRESENTATION_POLICY
    + " "
    + END_TO_END_EXECUTION_POLICY
    + " "
    + EXECUTION_PLAN_POLICY
    + " "
    + ASK_OR_CONTINUE_POLICY
    + (" " + EXTRA_SYSTEM_PROMPT if EXTRA_SYSTEM_PROMPT else "")
)


def shared_context_for_cwd(cwd: str, *, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Return no copied provider context.

    Kept as a compatibility seam while the typed P1 context compiler is built.
    Native provider instruction sources own durable repository guidance.
    """

    del cwd, max_chars
    return ""


def inject_shared_context(
    cwd: str,
    user_text: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Wrap a fallback prompt with only Helios-owned neutral policy."""

    del cwd, max_chars
    return f"{PRESENTATION_POLICY} {END_TO_END_EXECUTION_POLICY}\n\nUser request:\n{user_text}"


def get_codex_developer_instructions(extra: str | None = None) -> str:
    """Build current Codex developer instructions with optional site extra text."""
    site = EXTRA_SYSTEM_PROMPT if extra is None else extra
    return (
        "Follow the user request and the repository's native AGENTS.md instructions. "
        "Do not infer provider roles, tandem review, delegation, or additional scope "
        "unless the accepted Work context or user request explicitly requires it. "
        + PRESENTATION_POLICY
        + " "
        + END_TO_END_EXECUTION_POLICY
        + " "
        + EXECUTION_PLAN_POLICY
        + " "
        + ASK_OR_CONTINUE_POLICY
        + (" " + site if site else "")
    )


def refresh_extra_system_prompt(config_home: str | None = None) -> str:
    """Reload system-prompt.d/*.md in place for new sessions and turns."""
    global EXTRA_SYSTEM_PROMPT, CODEX_DEVELOPER_INSTRUCTIONS
    EXTRA_SYSTEM_PROMPT = load_extra_system_prompt(config_home=config_home)
    CODEX_DEVELOPER_INSTRUCTIONS = get_codex_developer_instructions(EXTRA_SYSTEM_PROMPT)
    return EXTRA_SYSTEM_PROMPT


def instruction_prompt_digest(provider: str, extra: str | None = None) -> str:
    """Short deterministic digest of the active Helios policy prompt for diagnostics."""
    if provider == "anthropic":
        body = build_claude_system_prompt(extra=extra)
    elif provider == "openai":
        body = get_codex_developer_instructions(extra=extra)
    else:
        site = EXTRA_SYSTEM_PROMPT if extra is None else extra
        body = f"{PRESENTATION_POLICY}\n{END_TO_END_EXECUTION_POLICY}\n{site}".strip()
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
