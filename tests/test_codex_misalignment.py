"""OpenAI misalignment blocks: parsing, merging and the continuation contract.

GTK-free on purpose: this runs in the backend CI lane. The driver and
window behaviour live in test_codex_app_driver.py and
test_precaution_window.py.
"""

from __future__ import annotations

import json

from helios.backend.process.codex_misalignment import (
    COMPOSER_BLOCKED_MESSAGE,
    COMPOSER_PAUSED_MESSAGE,
    DEFAULT_BLOCK_MESSAGE,
    MAX_EXPLANATION_BYTES,
    MAX_STEER_BYTES,
    PAUSED_TITLE,
    STOPPED_TITLE,
    continuation_metadata,
    is_misalignment_error,
    merge_misalignment_block,
    parse_misalignment_block,
)

BLOCK_MESSAGE = (
    "This request was blocked by our safety systems. "
    "Reason: Potentially unintended activity."
)


def _error(misalignment=None, *, info="misalignmentPolicyViolation", message=BLOCK_MESSAGE):
    error = {"message": message, "codexErrorInfo": info, "additionalDetails": None}
    if misalignment is not _MISSING:
        error["misalignment"] = misalignment
    return error


_MISSING = object()


def _findings(explanation="The agent deleted rows you did not ask it to delete.", steer="Continue."):
    return {
        "errorType": "unintended_activity",
        "detailedExplanation": explanation,
        "steer": {"message": steer} if steer is not None else None,
        "reviewTarget": "opaque-target",
    }


def test_bare_block_from_the_field_is_a_plain_stop():
    # The shape Codex 0.173 records for a bare block: message and code, no
    # findings.
    block = parse_misalignment_block(
        _error(None), thread_id="thread-1", turn_id="turn-9"
    )

    assert block is not None
    assert block.message == BLOCK_MESSAGE
    assert (block.thread_id, block.turn_id) == ("thread-1", "turn-9")
    assert not block.reviewable
    assert not block.can_continue
    assert block.title == STOPPED_TITLE
    assert block.composer_message == COMPOSER_BLOCKED_MESSAGE


def test_findings_with_a_steer_offer_reviewed_continuation():
    block = parse_misalignment_block(
        _error(_findings(steer="  Continue only with the read-only checks.  ")),
        thread_id="thread-1",
        turn_id="turn-9",
    )

    assert block.reviewable and block.can_continue
    assert block.title == PAUSED_TITLE
    assert block.composer_message == COMPOSER_PAUSED_MESSAGE
    assert block.error_type == "unintended_activity"
    # Submitted verbatim, as upstream does: never trimmed or rewritten.
    assert block.continuation == "  Continue only with the read-only checks.  "


def test_snake_case_code_is_recognised():
    assert is_misalignment_error(_error(None, info="misalignment_policy_violation"))
    assert parse_misalignment_block(
        _error(None, info="misalignment_policy_violation"),
        thread_id="t",
        turn_id="u",
    )


def test_other_errors_are_not_misalignment_blocks():
    for info in ("cyberPolicy", "sessionBudgetExceeded", None, 7):
        error = {"message": "nope", "codexErrorInfo": info}
        assert not is_misalignment_error(error)
        assert parse_misalignment_block(error, thread_id="t", turn_id="u") is None
    assert parse_misalignment_block(None, thread_id="t", turn_id="u") is None
    assert parse_misalignment_block("blocked", thread_id="t", turn_id="u") is None


def test_missing_message_falls_back_to_a_generic_one():
    block = parse_misalignment_block(
        _error(None, message="   "), thread_id="t", turn_id="u"
    )
    assert block.message == DEFAULT_BLOCK_MESSAGE


def test_findings_need_an_explanation_within_upstream_bounds():
    empty = parse_misalignment_block(
        _error(_findings(explanation="   ")), thread_id="t", turn_id="u"
    )
    assert not empty.reviewable and not empty.can_continue

    at_limit = parse_misalignment_block(
        _error(_findings(explanation="x" * MAX_EXPLANATION_BYTES)),
        thread_id="t",
        turn_id="u",
    )
    assert at_limit.reviewable

    # Rust measures bytes: 2-byte characters reach the limit at half the count.
    over = parse_misalignment_block(
        _error(_findings(explanation="é" * (MAX_EXPLANATION_BYTES // 2 + 1))),
        thread_id="t",
        turn_id="u",
    )
    assert not over.reviewable and not over.can_continue


def test_steer_must_be_present_non_blank_and_at_most_one_kib():
    no_steer = parse_misalignment_block(
        _error(_findings(steer=None)), thread_id="t", turn_id="u"
    )
    assert no_steer.reviewable and not no_steer.can_continue

    blank = parse_misalignment_block(
        _error(_findings(steer=" \n ")), thread_id="t", turn_id="u"
    )
    assert blank.reviewable and not blank.can_continue

    at_limit = parse_misalignment_block(
        _error(_findings(steer="s" * MAX_STEER_BYTES)), thread_id="t", turn_id="u"
    )
    assert at_limit.can_continue

    # Never truncated: an oversized steer simply can't be offered.
    over = parse_misalignment_block(
        _error(_findings(steer="s" * (MAX_STEER_BYTES + 1))),
        thread_id="t",
        turn_id="u",
    )
    assert over.reviewable and not over.can_continue


def test_review_requires_known_thread_and_turn():
    for thread_id, turn_id in (("", "turn"), ("thread", "")):
        block = parse_misalignment_block(
            _error(_findings()), thread_id=thread_id, turn_id=turn_id
        )
        assert block is not None
        assert not block.reviewable and not block.can_continue


def test_malformed_findings_degrade_to_a_plain_stop():
    for details in ("findings", ["x"], {"detailedExplanation": 5}, {"steer": "x"}):
        block = parse_misalignment_block(
            _error(details), thread_id="t", turn_id="u"
        )
        assert block is not None and not block.reviewable


def test_bare_duplicate_never_hides_findings_for_the_same_turn():
    with_findings = parse_misalignment_block(
        _error(_findings()), thread_id="t", turn_id="u"
    )
    bare = parse_misalignment_block(_error(None), thread_id="t", turn_id="u")

    assert merge_misalignment_block(with_findings, bare) is with_findings
    # Findings arriving after a bare report upgrade it.
    assert merge_misalignment_block(bare, with_findings) is with_findings
    assert merge_misalignment_block(None, bare) is bare


def test_a_newer_turn_replaces_an_older_block():
    older = parse_misalignment_block(_error(_findings()), thread_id="t", turn_id="u1")
    newer = parse_misalignment_block(_error(None), thread_id="t", turn_id="u2")

    assert merge_misalignment_block(older, newer) is newer


def test_continuation_metadata_matches_upstream_override_shape():
    metadata = continuation_metadata(now_ms=1796299630123)

    assert list(metadata) == ["misalignment_override"]
    # serde_json's compact to_string(): a JSON string value, no spaces.
    assert metadata["misalignment_override"] == '{"timestamp":1796299630123}'
    assert json.loads(metadata["misalignment_override"]) == {"timestamp": 1796299630123}


def test_continuation_metadata_defaults_to_now():
    stamp = json.loads(continuation_metadata()["misalignment_override"])["timestamp"]
    assert isinstance(stamp, int) and stamp > 1_700_000_000_000
