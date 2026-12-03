"""The transcript card for an OpenAI precaution block, as a real widget."""

from __future__ import annotations

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

if not Gtk.init_check():
    pytest.skip("no display", allow_module_level=True)
Adw.init()

from helios.backend.process.codex_misalignment import (  # noqa: E402
    PAUSED_TITLE,
    STOPPED_TITLE,
    parse_misalignment_block,
)
from helios.widgets.precaution_card import PrecautionCard  # noqa: E402

MESSAGE = (
    "This request was blocked by our safety systems. "
    "Reason: Potentially unintended activity."
)


def _block(findings: bool):
    return parse_misalignment_block(
        {
            "message": MESSAGE,
            "codexErrorInfo": "misalignmentPolicyViolation",
            "misalignment": (
                {
                    "detailedExplanation": "The agent resumed a deletion.",
                    "steer": {"message": "Continue read-only."},
                }
                if findings
                else None
            ),
        },
        thread_id="thread-1",
        turn_id="turn-1",
    )


def _callbacks(calls):
    return {
        "on_continue": lambda block: calls.append(("continue", block)),
        "on_fresh_thread": lambda block: calls.append(("fresh-thread", block)),
        "on_new_chat": lambda block: calls.append(("new-chat", block)),
    }


def test_stopped_chat_offers_a_new_thread_first_and_no_continue():
    calls = []
    card = PrecautionCard(_block(findings=False), **_callbacks(calls))

    assert card.title_label.get_label() == STOPPED_TITLE
    assert list(card.buttons) == ["fresh-thread", "new-chat"]
    assert card.buttons["fresh-thread"].has_css_class("suggested-action")
    assert card.findings is None

    card.buttons["fresh-thread"].emit("clicked")
    assert calls == [("fresh-thread", card.block)]


def test_paused_chat_shows_findings_and_offers_reviewed_continuation():
    calls = []
    card = PrecautionCard(_block(findings=True), **_callbacks(calls))

    assert card.title_label.get_label() == PAUSED_TITLE
    assert list(card.buttons) == ["continue", "fresh-thread", "new-chat"]
    assert card.buttons["continue"].has_css_class("suggested-action")
    assert not card.buttons["fresh-thread"].has_css_class("suggested-action")
    # The findings are visible before anyone can continue.
    assert card.findings is not None and card.findings.get_expanded()

    card.buttons["continue"].emit("clicked")
    assert calls == [("continue", card.block)]


def test_resolved_card_retires_its_actions():
    calls = []
    card = PrecautionCard(_block(findings=True), **_callbacks(calls))

    card.set_resolved("Continued in a new thread below.")
    for button in card.buttons.values():
        button.emit("clicked")

    assert calls == []
    assert card.resolved
    assert not card.actions.get_visible()
    assert all(not button.get_sensitive() for button in card.buttons.values())
    assert card.status_label.get_visible()
    assert card.status_label.get_label() == "Continued in a new thread below."
    card.set_busy(False)  # a late hand-back cannot revive a resolved card
    assert all(not button.get_sensitive() for button in card.buttons.values())


def test_busy_card_holds_its_buttons():
    card = PrecautionCard(_block(findings=False), **_callbacks([]))

    card.set_busy(True)
    assert all(not button.get_sensitive() for button in card.buttons.values())
    card.set_busy(False)
    assert all(button.get_sensitive() for button in card.buttons.values())
