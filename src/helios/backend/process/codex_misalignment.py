"""OpenAI misalignment blocks: recognise them, keep the findings, continue.

OpenAI's agent safety monitor can fail a Codex turn with
``codexErrorInfo == "misalignmentPolicyViolation"``. The provider message
reads like "This request was blocked by our safety systems. Reason:
Potentially unintended activity." An ordinary retry in the same thread is
blocked again, so a bare error line left the chat at a dead end.

App Server attaches optional public findings to the *live* error only
(``TurnError.misalignment``). Codex never writes them to rollout storage,
so they are gone after the notification:

* ``detailedExplanation``: what the monitor detected. A client may only
  offer continuation after showing it.
* ``steer.message``: the instruction to submit as the next turn's user
  input if the user acknowledges the findings.
* ``errorType`` / ``reviewTarget``: an open classification and an opaque
  target. Helios displays neither and does not echo ``reviewTarget``.

This follows Codex's own client (openai/codex
``tui/src/chatwidget/misalignment_policy.rs`` and
``tui/src/app/misalignment_policy.rs``). Ordinary input stays blocked. A
live review with a non-empty explanation (at most 64 KiB) and a steer (at
most 1 KiB) may be acknowledged, which sends a ``turn/start`` whose only
input is the steer text and whose ``responsesapiClientMetadata`` carries
``misalignment_override`` = ``{"timestamp":<ms>}``. Without a review, the
only way on is another chat.

GTK-free so the parsing and the continuation contract run in the backend
CI lane.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

MISALIGNMENT_ERROR_INFO = "misalignmentPolicyViolation"
# Rollout/core spelling. App Server v2 sends camelCase; accept both so a
# replayed or older payload is still recognised.
_ERROR_INFO_SPELLINGS = frozenset({MISALIGNMENT_ERROR_INFO, "misalignment_policy_violation"})

# Upstream bounds (Rust ``str::len`` counts UTF-8 bytes): findings above
# 64 KiB are dropped as unreviewable, and a steer is never truncated, only
# refused when empty or above 1 KiB.
MAX_EXPLANATION_BYTES = 64 * 1024
MAX_STEER_BYTES = 1024

OVERRIDE_METADATA_KEY = "misalignment_override"

DEFAULT_BLOCK_MESSAGE = "This request was blocked by OpenAI's safety systems."

PAUSED_TITLE = "Chat paused as a precaution"
STOPPED_TITLE = "Chat stopped as a precaution"
PAUSED_BODY = (
    "OpenAI couldn't confirm the agent was interpreting your instructions "
    "correctly. Review what it detected before deciding to continue."
)
STOPPED_BODY = (
    "OpenAI couldn't confirm the agent was acting safely and following your "
    "instructions, so this thread won't accept new messages. Retrying here "
    "would only be blocked again."
)
COMPOSER_BLOCKED_MESSAGE = (
    "OpenAI stopped this chat as a precaution, so it won't accept new "
    "messages. Use the notice in the transcript to continue in a new thread."
)
COMPOSER_PAUSED_MESSAGE = (
    "OpenAI paused this chat as a precaution. Review the findings in the "
    "transcript, then acknowledge them or continue in a new chat."
)


@dataclass(frozen=True)
class MisalignmentBlock:
    """One provider-blocked turn, with its live findings when supplied."""

    thread_id: str
    turn_id: str
    message: str
    error_type: str = ""
    explanation: str = ""
    continuation: str = ""

    @property
    def reviewable(self) -> bool:
        """True when OpenAI supplied findings Helios can show."""

        return bool(self.explanation)

    @property
    def can_continue(self) -> bool:
        """True when the user may acknowledge the findings and continue."""

        return bool(self.explanation and self.continuation)

    @property
    def title(self) -> str:
        return PAUSED_TITLE if self.reviewable else STOPPED_TITLE

    @property
    def body(self) -> str:
        return PAUSED_BODY if self.reviewable else STOPPED_BODY

    @property
    def composer_message(self) -> str:
        return COMPOSER_PAUSED_MESSAGE if self.reviewable else COMPOSER_BLOCKED_MESSAGE

    def identity(self) -> tuple[str, str]:
        return (self.thread_id, self.turn_id)


def is_misalignment_error(error: Any) -> bool:
    """Whether a TurnError-shaped dict is an OpenAI misalignment block."""

    return (
        isinstance(error, dict)
        and isinstance(error.get("codexErrorInfo"), str)
        and error["codexErrorInfo"] in _ERROR_INFO_SPELLINGS
    )


def parse_misalignment_block(
    error: Any,
    *,
    thread_id: str,
    turn_id: str,
) -> MisalignmentBlock | None:
    """Return the block a TurnError describes, or ``None`` for other errors.

    Findings need a known thread and turn, as upstream ties a review to them,
    and a usable explanation. Without both the block is a plain stop.
    """

    if not is_misalignment_error(error):
        return None
    message = _clean_text(error.get("message")) or DEFAULT_BLOCK_MESSAGE
    thread_id = str(thread_id or "")
    turn_id = str(turn_id or "")
    error_type = explanation = continuation = ""
    details = error.get("misalignment")
    if isinstance(details, dict):
        error_type = _clean_text(details.get("errorType"))
        text = details.get("detailedExplanation")
        if (
            isinstance(text, str)
            and text.strip()
            and len(text.encode("utf-8")) <= MAX_EXPLANATION_BYTES
        ):
            explanation = text.strip()
        steer = details.get("steer")
        steer_text = steer.get("message") if isinstance(steer, dict) else None
        if (
            isinstance(steer_text, str)
            and steer_text.strip()
            and len(steer_text.encode("utf-8")) <= MAX_STEER_BYTES
        ):
            # Submitted verbatim. Never trimmed or rewritten.
            continuation = steer_text
    if not (thread_id and turn_id and explanation):
        explanation = continuation = ""
    return MisalignmentBlock(
        thread_id=thread_id,
        turn_id=turn_id,
        message=message,
        error_type=error_type,
        explanation=explanation,
        continuation=continuation,
    )


def merge_misalignment_block(
    current: MisalignmentBlock | None,
    incoming: MisalignmentBlock,
) -> MisalignmentBlock:
    """Pick the block to keep when the same failure is reported twice.

    App Server reports one failure through both ``error`` and
    ``turn/completed``. A duplicate without findings must not hide findings
    already received for the same turn, but a newer turn always replaces an
    older one.
    """

    if (
        current is not None
        and current.identity() == incoming.identity()
        and current.reviewable
        and not incoming.reviewable
    ):
        return current
    return incoming


def continuation_metadata(now_ms: int | None = None) -> dict[str, str]:
    """``responsesapiClientMetadata`` acknowledging the displayed findings.

    Matches upstream's ``serde_json::json!({"timestamp": ms}).to_string()``:
    compact JSON in a string value.
    """

    if now_ms is None:
        now_ms = int(time.time() * 1000)
    return {
        OVERRIDE_METADATA_KEY: json.dumps(
            {"timestamp": int(now_ms)},
            separators=(",", ":"),
        )
    }


def _clean_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""
