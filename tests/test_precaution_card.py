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
from helios.backend.transcript import Turn  # noqa: E402
from helios.widgets.precaution_card import PrecautionCard  # noqa: E402
from helios.widgets.transcript_view import TranscriptView  # noqa: E402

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


def test_card_added_while_history_batches_in_lands_after_it():
    # Reopening a blocked chat re-adds its card while set_session is still
    # rendering history in idle batches; the card must follow that history.
    view = TranscriptView()
    view.show_live_session("/tmp/demo", "gpt-demo")
    view._bulk_loading = True
    card = view.append_precaution_card(_block(findings=False))

    assert card.get_parent() is None
    assert view.holds_precaution_card(card)

    view.append_turn(Turn(role="user", text_parts=["history that was still loading"]))
    view._finish_bulk_load()

    assert card.get_parent() is view._list
    assert view._list.get_last_child() is card
    assert view.holds_precaution_card(card)

    view.remove_precaution_card(card)
    assert card.get_parent() is None
    assert not view.holds_precaution_card(card)


def test_deferred_card_is_dropped_with_the_session_it_belonged_to():
    view = TranscriptView()
    view.show_live_session("/tmp/demo", "gpt-demo")
    view._bulk_loading = True
    card = view.append_precaution_card(_block(findings=False))

    view.remove_precaution_card(card)
    assert not view.holds_precaution_card(card)

    again = view.append_precaution_card(_block(findings=False))
    view.set_session(None)  # switching chats clears pending tail rows too
    assert not view.holds_precaution_card(again)


@pytest.mark.parametrize("abandon", ["fresh chat", "no session"])
def test_an_abandoned_history_load_does_not_hide_a_later_card(abandon):
    view = TranscriptView()
    view.show_live_session("/tmp/demo", "gpt-demo")
    view._bulk_loading = True  # a history render was still batching in…
    if abandon == "fresh chat":  # …when the user started a new chat
        view.show_live_session("/tmp/demo", "gpt-demo")
    else:
        view.set_session(None)
        view.show_live_session("/tmp/demo", "gpt-demo")

    card = view.append_precaution_card(_block(findings=False))

    assert card.get_parent() is view._list
