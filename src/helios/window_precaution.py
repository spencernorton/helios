"""Recover a GPT chat that OpenAI paused or stopped as a precaution.

Behaviour-preserving mixin: every method runs on the composed MainWindow and
is also callable unbound on a test double, the same pattern as the other
``window_*`` mixins.

OpenAI's misalignment monitor fails a turn with ``misalignmentPolicyViolation``
and then refuses that thread's ordinary input (see
``backend/process/codex_misalignment.py``). The Codex driver latches the
block and refuses ordinary sends. This mixin turns it into a transcript card
with three ways forward:

* acknowledge OpenAI's live findings and send its continuation request, only
  when OpenAI offered one, and only after a second confirmation;
* continue in a fresh GPT thread inside the same chat, with the Work's
  continuity capsule carrying the essential context forward;
* start an empty chat in the same folder.
"""

from __future__ import annotations

import gi

gi.require_version("Adw", "1")
from gi.repository import Adw  # noqa: E402

from helios.backend import model_catalog
from helios.backend.process.codex_misalignment import MisalignmentBlock
from helios.backend.process.message_queue import MessageDelivery
from helios.log import get_logger
from helios.widgets.activity_indicator import STATE_THINKING

_log = get_logger("precaution")

CONTINUED_STATUS = "You acknowledged OpenAI's findings and this chat continued."
FRESH_THREAD_STATUS = (
    "Continued in a new thread below. Helios carried the essential context "
    "forward."
)
STALE_NOTICE = "This notice is out of date, so nothing was sent."


def _mw():
    from helios import main_window

    return main_window


class WindowPrecautionMixin:
    # ── driver signals ──

    def _on_codex_misalignment_blocked(self, drv, block: MisalignmentBlock) -> None:
        """Latch arrived: show the card and hand undeliverable rows back."""

        if getattr(self, "_destroyed", False):
            return
        # Rows queued during the blocked turn are handed back from the
        # terminal result (MainWindow._on_turn_result), once the turn has
        # settled; the block can arrive through App Server's ``error``
        # notification well before that.
        if not self._drv_is_current(drv):
            self._toast(
                "OpenAI paused a GPT chat in the background as a precaution. "
                "Open it to see your options.",
                timeout=8,
            )
            return
        WindowPrecautionMixin._show_misalignment_card(self, drv)
        self._toast(block.title)

    def _on_codex_misalignment_cleared(self, drv, block: MisalignmentBlock) -> None:
        """A later turn started: the card's actions no longer apply."""

        pending = getattr(self, "_misalignment_continuations", None)
        if isinstance(pending, dict):
            pending.pop(id(drv), None)
        current = getattr(self, "_misalignment_card", None)
        if current is None:
            return
        card_drv, card = current
        if card_drv is drv and card.block == block:
            card.set_resolved(CONTINUED_STATUS)
            self._misalignment_card = None

    def _misalignment_echo(self, drv, message: str) -> str:
        """Classify a driver error line that the card already explains.

        ``"provider"``: the provider's own block message, which the card
        quotes. ``"refusal"``: Helios refusing a send to the blocked thread.
        Empty for anything else.
        """

        block = getattr(drv, "misalignment_block", None)
        if not isinstance(block, MisalignmentBlock):
            return ""
        text = str(message or "").strip()
        if text == block.message:
            return "provider"
        if text == block.composer_message:
            return "refusal"
        return ""

    def _consume_failed_continuation(self, drv, text: str) -> bool:
        """Claim a pending native prompt that was OpenAI's steer, not a draft.

        Called wherever MainWindow takes back a native prompt that failed
        before acceptance (synchronous refusal, asynchronous rejection, exit,
        close). Returns True when ``text`` was this driver's staged
        continuation, which is then discarded and its card's actions handed
        back.
        """

        pending = getattr(self, "_misalignment_continuations", None)
        if not isinstance(pending, dict):
            return False
        entry = pending.get(id(drv))
        if entry is None or entry[0] is not drv or entry[1] != text:
            return False
        del pending[id(drv)]
        mw = _mw().MainWindow
        anchor = mw._native_recovery_anchor_for(self, drv)
        if anchor is not None and anchor.text == text:
            # Stop staged the steer as FIRST of a recovery boundary. Retire
            # that boundary too, or a later rejection would restore the steer
            # from it, and release the user's own drafts held behind it.
            mw._take_native_recovery_anchor(self, drv)
            if not getattr(self, "_destroyed", False) and self._drv_is_current(drv):
                mw._restore_native_unsent_drafts(self, drv)
        card = WindowPrecautionMixin._current_misalignment_card(self, drv, entry[2])
        if card is not None:
            card.set_busy(False)
        return True

    # ── card ──

    def _show_misalignment_card(self, drv) -> None:
        """Render (or refresh) the card for ``drv``'s latched block."""

        block = getattr(drv, "misalignment_block", None)
        if not isinstance(block, MisalignmentBlock) or getattr(self, "_destroyed", False):
            return
        current = getattr(self, "_misalignment_card", None)
        if current is not None:
            card_drv, card = current
            if self._transcript.holds_precaution_card(card) and not card.resolved:
                if card_drv is drv and card.block == block:
                    return
                if card_drv is drv:
                    # Same chat, newer report (e.g. findings arrived after a
                    # bare duplicate): replace rather than stack two cards.
                    self._transcript.remove_precaution_card(card)
            self._misalignment_card = None
        card = self._transcript.append_precaution_card(
            block,
            on_continue=lambda b: WindowPrecautionMixin._confirm_misalignment_continuation(
                self, drv, b
            ),
            on_fresh_thread=lambda b: WindowPrecautionMixin._continue_blocked_chat_in_fresh_thread(
                self, drv, b
            ),
            on_new_chat=lambda b: WindowPrecautionMixin._start_chat_after_misalignment(
                self, drv, b
            ),
        )
        if card is not None:
            self._misalignment_card = (drv, card)

    def _current_misalignment_card(self, drv, block: MisalignmentBlock):
        current = getattr(self, "_misalignment_card", None)
        if current is None:
            return None
        card_drv, card = current
        if card_drv is drv and card.block == block:
            return card
        return None

    # ── acknowledge and continue ──

    def _confirm_misalignment_continuation(self, drv, block: MisalignmentBlock) -> None:
        if getattr(self, "_destroyed", False):
            return
        if getattr(drv, "misalignment_block", None) != block or not block.can_continue:
            self._toast(STALE_NOTICE)
            return
        dialog = Adw.AlertDialog.new(
            "Continue this chat?",
            "Only continue if the activity OpenAI flagged is something you "
            "asked the agent to do. Helios will send OpenAI's continuation "
            f"request as your next message:\n\n“{block.continuation}”",
        )
        dialog.add_response("cancel", "Back")
        dialog.add_response("continue", "Acknowledge and continue")
        dialog.set_response_appearance("continue", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(_dialog, response: str) -> None:
            if response == "continue":
                WindowPrecautionMixin._send_misalignment_continuation(self, drv, block)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _send_misalignment_continuation(self, drv, block: MisalignmentBlock) -> MessageDelivery:
        """Dispatch the acknowledged steer through the native staging path.

        Mirrors the composer dispatch: the text is staged as the pending
        native user turn, so ``prompt-accepted`` records it in the Work ledger
        and shows it, and a refusal is never returned to the composer
        (it is OpenAI's text, not the user's draft).
        """

        if getattr(self, "_destroyed", False):
            return MessageDelivery("rejected")
        if (
            not self._drv_is_current(drv)
            or getattr(drv, "misalignment_block", None) != block
        ):
            self._toast(STALE_NOTICE)
            return MessageDelivery("rejected")
        mw = _mw().MainWindow
        guard = mw._execution_guard_for_driver(self, drv)
        if guard:
            self._toast(guard)
            return MessageDelivery("rejected")
        card = WindowPrecautionMixin._current_misalignment_card(self, drv, block)
        if card is not None:
            card.set_busy(True)
        self._stop_following()
        self._composer.set_busy(True)
        self._chat_toolbar.set_busy(True)
        self._activity.set_activity(STATE_THINKING)
        text = block.continuation
        self._native_pending_user[id(drv)] = (drv, text)
        # Marks the staged prompt as OpenAI's steer for every failure path
        # (see _consume_failed_continuation); cleared once the turn starts.
        pending = getattr(self, "_misalignment_continuations", None)
        if not isinstance(pending, dict):
            pending = {}
            self._misalignment_continuations = pending
        pending[id(drv)] = (drv, text, block)
        admissions = getattr(self, "_provider_dispatch_in_progress", None)
        if not isinstance(admissions, set):
            admissions = set()
            self._provider_dispatch_in_progress = admissions
        admissions.add(id(drv))
        try:
            delivery = drv.continue_after_misalignment(block)
        finally:
            admissions.discard(id(drv))
        if not isinstance(delivery, MessageDelivery):
            delivery = MessageDelivery("pending" if drv.is_busy else "rejected")
        if delivery.rejected or delivery.uncertain:
            mw._take_native_pending_user(self, drv)
            pending.pop(id(drv), None)
            if delivery.uncertain:
                _log.warning(
                    "misalignment continuation has unknown delivery; not retried"
                )
            if card is not None and delivery.rejected:
                card.set_busy(False)
            if not drv.is_busy and self._drv_is_current(drv):
                self._clear_busy_ui()
        return delivery

    # ── continue in a fresh thread ──

    def _continue_blocked_chat_in_fresh_thread(self, drv, block: MisalignmentBlock) -> bool:
        """Retire the blocked native thread; the next send opens a new one.

        The new thread belongs to the same Work, so Helios' continuity
        capsule (a scrubbed summary of this conversation) rides on its first
        prompt. That's the same mechanism a provider switch uses.
        """

        if getattr(self, "_destroyed", False):
            return False
        if not self._drv_is_current(drv) or getattr(drv, "misalignment_block", None) != block:
            self._toast("Open the blocked chat to continue it in a new thread.")
            return False
        if drv.is_busy:
            self._toast("Wait for the current turn to finish, then try again.")
            return False
        target = getattr(self, "_next_chat", None)
        project = getattr(target, "project", None)
        if (
            getattr(self, "_work_coordinator", None) is None
            or project is None
            or bool(getattr(project, "read_only", False))
        ):
            self._toast(
                "This chat can't continue in place. Start a new chat instead."
            )
            return False
        mw = _mw().MainWindow
        provider = self._driver_provider(drv) or model_catalog.PROVIDER_OPENAI
        selected = str(getattr(self, "_model", "") or "")
        model = (
            selected
            if model_catalog.provider_for(selected) == provider
            else str(
                getattr(drv, "_helios_requested_model", "")
                or getattr(drv, "model", "")
                or ""
            )
        )
        # Rows queued for the blocked thread can never be delivered there.
        mw._preserve_driver_queue(self, drv)
        outgoing_model, outgoing_sid, outgoing_path = mw._outgoing_leg_identity(
            self,
            old_provider=provider,
            old_model=model,
        )
        work_id = mw._ensure_work_for_outgoing_leg(
            self,
            old_provider=provider,
            old_model=outgoing_model,
            old_session_id=outgoing_sid,
        )
        if not work_id:
            self._toast("Helios could not establish continuity for this conversation.")
            return False
        card = WindowPrecautionMixin._current_misalignment_card(self, drv, block)
        switched = mw._execute_in_place_model_switch(
            self,
            work_id=work_id,
            old_provider=provider,
            old_model=outgoing_model,
            outgoing_session_id=outgoing_sid,
            outgoing_transcript_path=outgoing_path,
            new_provider=provider,
            new_model=outgoing_model,
            announce=False,
            fresh_thread=True,
        )
        if not switched:
            return False
        if card is not None:
            card.set_resolved(FRESH_THREAD_STATUS)
        self._misalignment_card = None
        self._toast(
            "Started a new GPT thread. Your next message carries this chat's "
            "context."
        )
        self._composer.grab_input_focus()
        return True

    # ── new chat ──

    def _start_chat_after_misalignment(self, drv, block: MisalignmentBlock) -> None:
        if getattr(self, "_destroyed", False):
            return
        target = getattr(self, "_next_chat", None)
        project = getattr(target, "project", None)
        if project is None or bool(getattr(project, "read_only", False)):
            _mw().MainWindow._start_new_chat(self, use_default_model=False)
            return
        self._show_fresh_chat_ui(project)
        self._composer.grab_input_focus()
