"""Window recovery for GPT chats OpenAI paused or stopped as a precaution.

No provider process and no widgets: the mixin methods run against small
stand-ins, as in test_checkpoint_dispatch_window.py. The real card widget is
covered by test_precaution_card.py.
"""

from __future__ import annotations

import types

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")

from helios import window_precaution  # noqa: E402
from helios.backend.process.codex_misalignment import (  # noqa: E402
    parse_misalignment_block,
)
from helios.backend.process.codex_app_driver import (  # noqa: E402
    NATIVE_DELIVERY_REJECTED,
)
from helios.backend.process.message_queue import MessageDelivery  # noqa: E402
from helios.main_window import MainWindow  # noqa: E402
from helios.window_precaution import WindowPrecautionMixin as Mixin  # noqa: E402

MESSAGE = (
    "This request was blocked by our safety systems. "
    "Reason: Potentially unintended activity."
)
STEER = "Continue with the read-only checks only."


def _block(*, findings: bool = False, turn_id: str = "turn-1"):
    details = (
        {
            "detailedExplanation": "The agent resumed a deletion nobody re-approved.",
            "steer": {"message": STEER},
        }
        if findings
        else None
    )
    return parse_misalignment_block(
        {
            "message": MESSAGE,
            "codexErrorInfo": "misalignmentPolicyViolation",
            "misalignment": details,
        },
        thread_id="thread-1",
        turn_id=turn_id,
    )


class _Card:
    def __init__(self, block, **callbacks) -> None:
        self.block = block
        self.callbacks = callbacks
        self.resolved = False
        self.status = ""
        self.busy = False
        self.parent = object()

    def get_parent(self):
        return self.parent

    def set_resolved(self, text: str) -> None:
        self.resolved = True
        self.status = text

    def set_busy(self, busy: bool) -> None:
        self.busy = busy


class _Transcript:
    def __init__(self) -> None:
        self.cards: list[_Card] = []
        self.removed: list[_Card] = []
        self.errors: list[str] = []

    def append_precaution_card(self, block, **callbacks):
        card = _Card(block, **callbacks)
        self.cards.append(card)
        return card

    def holds_precaution_card(self, card) -> bool:
        return card.parent is not None

    def remove_precaution_card(self, card) -> None:
        self.removed.append(card)
        card.parent = None

    def append_error(self, message: str) -> None:
        self.errors.append(message)


class _Driver:
    def __init__(self, block=None) -> None:
        self.misalignment_block = block
        self.is_busy = False
        self.continued = []
        self.delivery = MessageDelivery("pending")
        self.queue: list[tuple[int, str]] = []

    def queued_messages(self):
        return list(self.queue)

    def continue_after_misalignment(self, block):
        self.continued.append(block)
        return self.delivery


class _Recorder:
    def __init__(self) -> None:
        self.calls = []

    def set_busy(self, value) -> None:
        self.calls.append(("busy", value))

    def set_activity(self, value) -> None:
        self.calls.append(("activity", value))

    def clear(self) -> None:
        self.calls.append(("clear",))

    def grab_input_focus(self) -> None:
        self.calls.append(("focus",))


def _window(current):
    win = types.SimpleNamespace(
        _destroyed=False,
        _transcript=_Transcript(),
        _toasts=[],
        _native_pending_user={},
        _composer=_Recorder(),
        _chat_toolbar=_Recorder(),
        _activity=_Recorder(),
        _misalignment_card=None,
        _next_chat=types.SimpleNamespace(
            project=types.SimpleNamespace(read_only=False),
        ),
        _work_coordinator=object(),
        _model="gpt-6.1-sol",
        busy_cleared=0,
        fresh_chats=[],
    )
    win._drv_is_current = lambda drv: drv is current
    win._toast = lambda message, timeout=None: win._toasts.append(message)
    win._stop_following = lambda: None

    def _clear_busy_ui():
        win.busy_cleared += 1

    win._clear_busy_ui = _clear_busy_ui
    win._driver_provider = lambda _drv: "openai"
    win._show_fresh_chat_ui = lambda project: win.fresh_chats.append(project)
    return win


def test_visible_block_shows_one_card():
    block = _block()
    drv = _Driver(block)
    win = _window(drv)

    Mixin._on_codex_misalignment_blocked(win, drv, block)
    Mixin._on_codex_misalignment_blocked(win, drv, block)  # duplicate report

    assert [card.block for card in win._transcript.cards] == [block]
    assert win._misalignment_card == (drv, win._transcript.cards[0])
    assert win._toasts[0] == block.title


def test_blocked_queue_returns_from_the_terminal_result(monkeypatch):
    # The block can arrive through App Server's `error` notification while the
    # turn is still busy; the rows go back only once the result has settled.
    block = _block()
    drv = _Driver(block)
    drv.queue = [(4, "written during the blocked turn")]
    win = _window(drv)
    win._destroyed = True  # stop _on_turn_result right after the hand-back
    preserved = []
    monkeypatch.setattr(
        MainWindow,
        "_preserve_driver_queue",
        lambda _self, d, **_kw: preserved.append(d) or 1,
    )

    MainWindow._on_turn_result(win, drv, {"subtype": "error"})
    assert preserved == [drv]

    unblocked = _Driver(None)
    unblocked.queue = [(5, "normal follow-up")]
    MainWindow._on_turn_result(win, unblocked, {"subtype": "success"})
    assert preserved == [drv]


def test_background_block_toasts_without_a_card():
    block = _block()
    drv = _Driver(block)
    win = _window(current=None)

    Mixin._on_codex_misalignment_blocked(win, drv, block)

    assert win._transcript.cards == []
    assert "background" in win._toasts[0]


def test_findings_for_the_same_turn_replace_a_bare_card():
    bare = _block()
    drv = _Driver(bare)
    win = _window(drv)
    Mixin._on_codex_misalignment_blocked(win, drv, bare)
    first = win._transcript.cards[0]

    reviewed = _block(findings=True)
    drv.misalignment_block = reviewed
    Mixin._on_codex_misalignment_blocked(win, drv, reviewed)

    assert win._transcript.removed == [first]
    assert win._transcript.cards[-1].block == reviewed
    assert win._misalignment_card[1].block == reviewed


def test_error_lines_the_card_already_explains_are_classified():
    block = _block()
    drv = _Driver(block)
    win = _window(drv)

    assert Mixin._misalignment_echo(win, drv, MESSAGE) == "provider"
    assert Mixin._misalignment_echo(win, drv, block.composer_message) == "refusal"
    assert Mixin._misalignment_echo(win, drv, "Codex App Server is not connected") == ""
    assert Mixin._misalignment_echo(win, _Driver(None), MESSAGE) == ""


def test_driver_error_does_not_stack_the_provider_line_under_the_card(monkeypatch):
    block = _block()
    drv = _Driver(block)
    win = _window(drv)
    card = _Card(block)
    card.busy = True
    win._misalignment_card = (drv, card)
    win._return_native_pending_user = lambda _drv: False
    for name, value in {
        "_take_checkpoint_dispatch": None,
        "_quarantine_nonreplayable_native_recovery": False,
        "_restore_rejected_native_recovery_anchor": False,
        "_preserve_driver_queue": 0,
        "_sync_stuck_attempt_banner": None,
        "_complete_pending_model_switch_if_ready": None,
    }.items():
        monkeypatch.setattr(
            MainWindow,
            name,
            lambda *_a, _value=value, **_kw: _value,
        )

    MainWindow._on_driver_error(win, drv, MESSAGE)

    assert win._transcript.errors == []
    assert win._toasts == []
    assert card.busy is False  # actions handed back

    MainWindow._on_driver_error(win, drv, block.composer_message)
    assert win._transcript.errors == []
    assert win._toasts == [block.composer_message]

    MainWindow._on_driver_error(win, drv, "Codex App Server is not connected")
    assert win._transcript.errors == ["Codex App Server is not connected"]


def test_continuation_stages_the_steer_as_the_pending_native_turn(monkeypatch):
    block = _block(findings=True)
    drv = _Driver(block)
    win = _window(drv)
    card = _Card(block)
    win._misalignment_card = (drv, card)
    monkeypatch.setattr(MainWindow, "_execution_guard_for_driver", lambda *_a: "")

    delivery = Mixin._send_misalignment_continuation(win, drv, block)

    assert delivery.pending
    assert drv.continued == [block]
    # prompt-accepted renders it and records it in the Work ledger.
    assert win._native_pending_user[id(drv)] == (drv, STEER)
    assert card.busy is True
    assert ("busy", True) in win._composer.calls


def test_refused_continuation_never_lands_in_the_composer(monkeypatch):
    block = _block(findings=True)
    drv = _Driver(block)
    drv.delivery = MessageDelivery("rejected")
    win = _window(drv)
    card = _Card(block)
    win._misalignment_card = (drv, card)
    taken = []
    monkeypatch.setattr(MainWindow, "_execution_guard_for_driver", lambda *_a: "")
    monkeypatch.setattr(
        MainWindow,
        "_take_native_pending_user",
        lambda _self, d: taken.append(_self._native_pending_user.pop(id(d))[1]),
    )

    delivery = Mixin._send_misalignment_continuation(win, drv, block)

    assert delivery.rejected
    assert taken == [STEER]
    assert win._native_pending_user == {}
    assert card.busy is False
    assert win.busy_cleared == 1


def test_stale_continuation_sends_nothing(monkeypatch):
    reviewed = _block(findings=True, turn_id="turn-1")
    drv = _Driver(_block(findings=True, turn_id="turn-2"))
    win = _window(drv)
    monkeypatch.setattr(MainWindow, "_execution_guard_for_driver", lambda *_a: "")

    delivery = Mixin._send_misalignment_continuation(win, drv, reviewed)

    assert delivery.rejected
    assert drv.continued == []
    assert win._toasts == [window_precaution.STALE_NOTICE]
    assert win._native_pending_user == {}


def test_fresh_thread_keeps_provider_and_model_and_forces_a_new_thread(monkeypatch):
    block = _block()
    drv = _Driver(block)
    drv.queue = [(2, "queued")]
    win = _window(drv)
    card = _Card(block)
    win._misalignment_card = (drv, card)
    preserved = []
    switches = []
    monkeypatch.setattr(
        MainWindow,
        "_preserve_driver_queue",
        lambda _self, d, **_kw: preserved.append(d) or 1,
    )
    monkeypatch.setattr(
        MainWindow,
        "_outgoing_leg_identity",
        lambda _self, *, old_provider, old_model: (
            old_model,
            "thread-1",
            "/tmp/thread-1.jsonl",
        ),
    )
    monkeypatch.setattr(
        MainWindow,
        "_ensure_work_for_outgoing_leg",
        lambda _self, **_kw: "work-1",
    )
    monkeypatch.setattr(
        MainWindow,
        "_execute_in_place_model_switch",
        lambda _self, **kwargs: switches.append(kwargs) or True,
    )

    assert Mixin._continue_blocked_chat_in_fresh_thread(win, drv, block) is True

    assert preserved == [drv]
    assert switches == [
        {
            "work_id": "work-1",
            "old_provider": "openai",
            "old_model": "gpt-6.1-sol",
            "outgoing_session_id": "thread-1",
            "outgoing_transcript_path": "/tmp/thread-1.jsonl",
            "new_provider": "openai",
            "new_model": "gpt-6.1-sol",
            "announce": False,
            "fresh_thread": True,
        }
    ]
    assert card.resolved and card.status == window_precaution.FRESH_THREAD_STATUS
    assert win._misalignment_card is None


def test_fresh_thread_refuses_read_only_and_busy_chats(monkeypatch):
    block = _block()
    drv = _Driver(block)
    win = _window(drv)
    monkeypatch.setattr(
        MainWindow,
        "_execute_in_place_model_switch",
        lambda *_a, **_kw: pytest.fail("must not switch"),
    )

    drv.is_busy = True
    assert Mixin._continue_blocked_chat_in_fresh_thread(win, drv, block) is False

    drv.is_busy = False
    win._next_chat.project.read_only = True
    assert Mixin._continue_blocked_chat_in_fresh_thread(win, drv, block) is False


def test_new_chat_starts_in_the_same_folder():
    block = _block()
    drv = _Driver(block)
    win = _window(drv)

    Mixin._start_chat_after_misalignment(win, drv, block)

    assert win.fresh_chats == [win._next_chat.project]
    assert ("focus",) in win._composer.calls


def test_a_later_turn_resolves_the_card():
    block = _block(findings=True)
    drv = _Driver(block)
    win = _window(drv)
    card = _Card(block)
    win._misalignment_card = (drv, card)

    Mixin._on_codex_misalignment_cleared(win, drv, _block(findings=True, turn_id="other"))
    assert not card.resolved

    Mixin._on_codex_misalignment_cleared(win, drv, block)
    assert card.resolved and card.status == window_precaution.CONTINUED_STATUS
    assert win._misalignment_card is None


@pytest.mark.parametrize(
    "recover",
    ["_return_native_pending_user", "_preserve_native_pending_user"],
)
def test_asynchronously_failed_continuation_never_becomes_a_draft(monkeypatch, recover):
    # turn/start returned "pending" and its future rejected later: every
    # recovery path that hands a failed native prompt back must drop the steer.
    block = _block(findings=True)
    drv = _Driver(block)
    win = _window(drv)
    card = _Card(block)
    win._misalignment_card = (drv, card)
    monkeypatch.setattr(MainWindow, "_execution_guard_for_driver", lambda *_a: "")
    assert Mixin._send_misalignment_continuation(win, drv, block).pending
    assert card.busy is True
    drv._helios_native_delivery_state = NATIVE_DELIVERY_REJECTED

    # The stand-in window has no composer or draft-bucket plumbing: reaching
    # it would raise, so a clean False proves the text was discarded first.
    assert getattr(MainWindow, recover)(win, drv) is False

    assert win._native_pending_user == {}
    assert win._misalignment_continuations == {}
    assert card.busy is False


def test_only_the_staged_steer_is_claimed():
    block = _block(findings=True)
    drv = _Driver(block)
    win = _window(drv)
    win._misalignment_continuations = {id(drv): (drv, STEER, block)}

    assert not Mixin._consume_failed_continuation(win, drv, "the user's own draft")
    assert not Mixin._consume_failed_continuation(win, _Driver(block), STEER)
    assert Mixin._consume_failed_continuation(win, drv, STEER)
    assert win._misalignment_continuations == {}


def test_a_started_continuation_forgets_its_staging():
    block = _block(findings=True)
    drv = _Driver(block)
    win = _window(drv)
    win._misalignment_continuations = {id(drv): (drv, STEER, block)}

    Mixin._on_codex_misalignment_cleared(win, drv, block)

    assert win._misalignment_continuations == {}


def test_stop_staged_continuation_never_returns_from_its_recovery_anchor(monkeypatch):
    # Stop while the continuation's turn/start is on the wire: the steer is
    # FIRST of a recovery boundary and the user's follow-up sits behind it.
    from helios.main_window import _NativeRecoveryAnchor

    block = _block(findings=True)
    drv = _Driver(block)
    win = _window(drv)
    card = _Card(block)
    win._misalignment_card = (drv, card)
    released = []
    monkeypatch.setattr(MainWindow, "_execution_guard_for_driver", lambda *_a: "")
    monkeypatch.setattr(
        MainWindow,
        "_restore_native_unsent_drafts",
        lambda _self, d: released.append(list(_self._native_unsent_drafts["draft-key"])),
    )
    assert Mixin._send_misalignment_continuation(win, drv, block).pending
    win._native_recovery_anchors = {
        id(drv): _NativeRecoveryAnchor(drv, STEER, "draft-key", 0, None),
    }
    win._native_unsent_drafts = {"draft-key": ["my own follow-up"]}
    drv._helios_native_delivery_state = NATIVE_DELIVERY_REJECTED

    assert MainWindow._return_native_pending_user(win, drv) is False
    # A later cancellation or error finds no boundary left to restore.
    assert MainWindow._restore_rejected_native_recovery_anchor(win, drv) is False

    assert win._native_recovery_anchors == {}
    assert win._native_unsent_drafts == {"draft-key": ["my own follow-up"]}
    assert released == [["my own follow-up"]]
    assert card.busy is False


def test_anchor_restore_drops_a_staged_continuation_but_keeps_successors(monkeypatch):
    from helios.main_window import _NativeRecoveryAnchor

    block = _block(findings=True)
    drv = _Driver(block)
    win = _window(drv)
    win._misalignment_continuations = {id(drv): (drv, STEER, block)}
    win._native_unsent_drafts = {"draft-key": ["successor"]}
    monkeypatch.setattr(MainWindow, "_restore_native_unsent_drafts", lambda *_a: None)

    steer_anchor = _NativeRecoveryAnchor(drv, STEER, "draft-key", 0, None)
    assert MainWindow._restore_native_recovery_anchor_text(win, drv, steer_anchor)
    assert win._native_unsent_drafts == {"draft-key": ["successor"]}
    assert win._misalignment_continuations == {}

    # An ordinary FIRST still returns at its saved boundary.
    user_anchor = _NativeRecoveryAnchor(drv, "the user's FIRST", "draft-key", 0, None)
    assert MainWindow._restore_native_recovery_anchor_text(win, drv, user_anchor)
    assert win._native_unsent_drafts == {"draft-key": ["the user's FIRST", "successor"]}
