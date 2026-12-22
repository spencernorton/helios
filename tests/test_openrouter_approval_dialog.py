"""Real approval actions, complete command display and constrained windows."""

import gc
import os
import subprocess
import time
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk

from helios.widgets.question_dialog import present_question


COMMAND = "python3 - <<'PY'\n" + "print('inspection result')\n" * 80 + "# final command line\nPY"
EXACT = "Allow this exact command for this session"


def _payload():
    return {
        "presentation": "tool-approval", "allowOther": False, "requireExplicitChoice": True,
        "caption": "Working directory: /home/example/project",
        "grantScope": (
            "Session grants reset when this conversation closes or its permissions change. "
            "Only this exact command in this working directory is covered; "
            "it runs without a filesystem sandbox and its inputs may change."
        ),
        "approvalButtonLabels": {EXACT: "Allow exact command"},
        "detail": {"kind": "code", "title": "Command", "text": COMMAND},
        "questions": [{
            "header": "Tool approval",
            "question": "Allow OpenRouter to use Bash?\n\nOutput leaves this machine.\nSent to: DeepSeek via Test Provider",
            "options": ["Allow once", EXACT, "Deny"],
        }],
    }


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


def _settle():
    deadline = time.monotonic() + 0.25
    context = GLib.MainContext.default()
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        time.sleep(0.005)


@pytest.fixture
def show_dialog():
    Adw.init()
    windows = []

    def show(payload=None, width=900, height=700):
        window = Adw.Window(default_width=width, default_height=height)
        window.set_content(Gtk.Box())
        window.present()
        answers, dismissed = [], []
        dialog = present_question(window, payload or _payload(), answers.append,
                                  lambda: dismissed.append(True))
        windows.append(window)
        _settle()
        return window, dialog, answers, dismissed

    yield show
    for window in windows:
        window.destroy()
    _settle()


def test_approval_keeps_the_complete_command_out_of_the_alert_paragraph(show_dialog):
    _window, dialog, _answers, _dismissed = show_dialog()
    assert not isinstance(dialog, Adw.AlertDialog)
    widgets = list(_walk(dialog.get_child()))
    assert not any(isinstance(widget, Gtk.CheckButton) for widget in widgets)
    views = [widget for widget in widgets if isinstance(widget, Gtk.TextView)]
    assert len(views) == 1
    buffer = views[0].get_buffer()
    assert buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True) == COMMAND
    assert views[0].get_monospace() and not views[0].get_editable()
    assert any(isinstance(widget, Gtk.Label) and "Session grants reset" in widget.get_text()
               for widget in widgets)


@pytest.mark.parametrize("answer,label", [("Allow once", "Allow once"), (EXACT, "Allow exact command")])
def test_one_explicit_button_click_returns_the_original_grant(show_dialog, answer, label):
    window, _dialog, answers, dismissed = show_dialog()
    button = next(widget for widget in _walk(window)
                  if isinstance(widget, Gtk.Button) and widget.get_label() == label)
    button.emit("clicked")
    _settle()
    assert answers == [answer]
    assert not dismissed


@pytest.mark.parametrize("response", ["deny", "close", "force_close"])
def test_dismissal_and_late_responses_cannot_grant(show_dialog, response):
    window, dialog, answers, dismissed = show_dialog()
    allow = next(widget for widget in _walk(window)
                 if isinstance(widget, Gtk.Button) and widget.get_label() == "Allow once")
    if response == "deny":
        _button(window, "Deny").emit("clicked")
    else:
        getattr(dialog, response)()
    _settle()
    allow.emit("clicked")
    assert not answers
    assert dismissed == [True]


def test_native_question_ids_keep_their_answer_map(show_dialog):
    payload = _payload()
    payload["questions"][0]["id"] = "approval-id"
    window, _dialog, answers, _dismissed = show_dialog(payload)
    button = next(widget for widget in _walk(window)
                  if isinstance(widget, Gtk.Button) and widget.get_label() == "Allow once")
    button.emit("clicked")
    assert answers == [{"approval-id": {"answers": ["Allow once"]}}]


@pytest.mark.parametrize("width,height", [(900, 700), (460, 600)])
def test_consent_buttons_fit_the_window_with_a_long_command(show_dialog, width, height):
    window, dialog, _answers, _dismissed = show_dialog(width=width, height=height)
    assert dialog.get_child().get_width() >= min(width - 120, 550)
    labels = {"Deny", "Allow once", "Allow exact command"}
    buttons = [widget for widget in _walk(window)
               if isinstance(widget, Gtk.Button) and widget.get_label() in labels]
    assert len(buttons) == 3
    for button in buttons:
        ok, bounds = button.compute_bounds(window)
        assert ok and button.get_mapped()
        assert bounds.get_x() >= 0 and bounds.get_y() >= 0
        assert bounds.get_x() + bounds.get_width() <= window.get_width()
        assert bounds.get_y() + bounds.get_height() <= window.get_height()
    # Optional local visual evidence, never needed by CI or the live desktop.
    output = os.environ.get("HELIOS_APPROVAL_SCREENSHOTS")
    if output:
        assert os.environ.get("DISPLAY"), "Screenshot requires the isolated Xvfb display"
        destination = Path(output) / f"approval-{width}x{height}.png"
        destination.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["import", "-window", "root", str(destination)], check=True)
    assert len([widget for widget in _walk(dialog.get_child())
                if isinstance(widget, Gtk.ScrolledWindow)]) == 1


def _button(root, label):
    return next(widget for widget in _walk(root)
                if isinstance(widget, Gtk.Button) and widget.get_label() == label)


def test_a_short_command_gets_a_compact_dialog(show_dialog):
    payload = _payload()
    payload["detail"]["text"] = "ls -la"
    _window, short, _answers, _dismissed = show_dialog(payload)
    _window, long, _answers, _dismissed = show_dialog()
    assert short.get_child().get_height() < long.get_child().get_height() - 100


@pytest.mark.parametrize("kind", ["long caption", "diff", "plan"])
def test_a_short_approval_fits_its_text(show_dialog, kind):
    """A long caption used to hide the question, and a short plan left a gap."""
    payload = _plan() if kind == "plan" else _payload()
    if kind == "long caption":
        payload["caption"] = "Working directory: /srv/maple\n" + "A sub-agent asked for this. " * 9
        payload["detail"]["text"] = "ls"
    elif kind == "diff":
        payload["detail"] = {"kind": "diff", "title": "a.py", "text": "--- a.py\n+++ a.py\n@@ -1 +1,2 @@\n x = 1\n+y = 2\n"}
    _window, dialog, _answers, _dismissed = show_dialog(payload)
    for _ in range(3):
        _settle()
    scroller = next(w for w in _walk(dialog.get_child()) if isinstance(w, Gtk.ScrolledWindow))
    position, width = scroller.get_vadjustment(), scroller.get_width()
    needed = scroller.get_child().measure(Gtk.Orientation.VERTICAL, width)[1]
    assert position.get_value() == 0 and needed > 80
    assert abs(scroller.get_height() - needed) <= 1


@pytest.mark.parametrize("kind", ["approval", "plan", "question"])
def test_an_answered_dialog_leaves_memory(show_dialog, kind):
    question = {"questions": [{"id": "q", "header": "Pick", "question": "Which?", "options": ["A", "B"]}]}
    shown = show_dialog({"approval": _payload, "plan": _plan, "question": lambda: question}[kind]())
    released = []
    shown[1].weak_ref(lambda: released.append(True))
    shown[1].force_close()
    del shown
    for _ in range(4):
        _settle()
        gc.collect()
    assert released


def _plan():
    return {
        "presentation": "plan-review", "allowOther": True, "requireExplicitChoice": True,
        "feedback": "Revise", "suggested": "Approve",
        "detail": {"kind": "markdown", "text": "# Plan\n\n1. Change <one> & only one constant."},
        "questions": [{"header": "Plan review", "question": "Approve this plan?", "options": [
            {"label": "Approve", "description": "Start the work."}, {"label": "Revise"},
            {"label": "Reject and Exit"}]}],
    }


@pytest.mark.parametrize("width,height", [(900, 700), (460, 600)])
def test_plan_review_buttons_fit(show_dialog, width, height):
    window, dialog, answers, _dismissed = show_dialog(_plan(), width, height)
    assert not isinstance(dialog, Adw.AlertDialog)
    for label in ("Approve", "Revise", "Reject and Exit"):
        ok, bounds = _button(window, label).compute_bounds(window)
        assert ok and bounds.get_x() >= 0
        assert bounds.get_x() + bounds.get_width() <= window.get_width()
        assert bounds.get_y() + bounds.get_height() <= window.get_height()
    row = next(widget for widget in _walk(window) if isinstance(widget, Adw.EntryRow))
    _ok, approve = _button(window, "Approve").compute_bounds(window)
    assert 2 * approve.get_width() > row.get_width() - 40  # no empty third place
    _button(window, "Approve").emit("clicked")
    assert answers == ["Approve"]


@pytest.mark.parametrize("payload", [_payload, _plan])
def test_a_stray_key_answers_nothing(show_dialog, payload):
    """The dialog can open while someone types. A focused button takes their
    next space, and a default button their next Enter."""
    _window, dialog, answers, dismissed = show_dialog(payload())
    assert isinstance(dialog.get_focus(), Gtk.ScrolledWindow)
    dialog.get_focus().activate()
    dialog.get_focus().activate_default()
    _settle()
    assert not answers and not dismissed


@pytest.mark.parametrize(("typed", "answer"), [
    ("Keep the old name", "Keep the old name"),
    ("", "Revise"),
    ("Revise", "Revise: Revise"),
    ("Approve", "Revise: Approve"),  # typed words never approve, and none get lost
    ("Deny", "Deny"),
])
def test_plan_changes_travel_with_the_revise_button(show_dialog, typed, answer):
    window, _dialog, answers, dismissed = show_dialog(_plan())
    entry = next(widget for widget in _walk(window) if isinstance(widget, Adw.EntryRow))
    entry.set_text(typed)
    assert _button(window, "Approve").get_sensitive() is not bool(typed)
    assert _button(window, "Revise").get_sensitive()
    _button(window, "Revise").emit("clicked")
    assert answers == [answer] and not dismissed


def test_an_approach_called_deny_says_that_it_starts_the_work(show_dialog):
    payload = {**_plan(), "approvalButtonLabels": {"Deny": "Start: Deny"}}
    payload["questions"][0]["options"].insert(1, {"label": "Deny"})
    window, _dialog, answers, dismissed = show_dialog(payload)
    assert "Deny" not in [widget.get_label() for widget in _walk(window) if isinstance(widget, Gtk.Button)]
    _button(window, "Start: Deny").emit("clicked")
    assert answers == ["Deny"] and not dismissed


def test_enter_sends_typed_plan_changes_and_nothing_else(show_dialog):
    window, dialog, answers, dismissed = show_dialog(_plan())
    entry = next(widget for widget in _walk(window) if isinstance(widget, Adw.EntryRow))
    entry.emit("entry-activated")
    assert not answers
    entry.set_text("Split it")
    entry.emit("entry-activated")
    assert answers == ["Split it"]
    _window, dialog, answers, dismissed = show_dialog(_plan())
    dialog.close()
    _settle()
    assert dismissed == [True] and not answers


def test_question_choices_are_plain_text_rows(show_dialog):
    payload = {"questions": [{"id": "q", "header": "Path", "question": "Which?", "options": [
        {"label": "Keep <b> & go", "description": "Fast & small"}, {"label": "Drop"}]}]}
    _window, dialog, answers, _dismissed = show_dialog(payload)
    extra = dialog.get_extra_child()
    texts = [widget.get_text() for widget in _walk(extra) if isinstance(widget, Gtk.Label)]
    assert "Keep <b> & go" in texts and "Fast & small" in texts and "Required" not in texts
    checks = [widget for widget in _walk(extra) if isinstance(widget, Gtk.CheckButton)]
    assert [check.get_active() for check in checks] == [True, False, False]

    entry = next(widget for widget in _walk(extra) if isinstance(widget, Adw.EntryRow))
    entry.set_text("My own way")
    assert [check.get_active() for check in checks] == [False, False, True]
    entry.set_text("  ")
    assert not dialog.get_response_enabled("submit")
    entry.set_text("My own way")
    dialog.emit("response", "submit")
    assert answers == [{"q": {"answers": ["My own way"]}}]


@pytest.mark.parametrize(("secret", "row"), [(False, Adw.EntryRow), (True, Adw.PasswordEntryRow)])
def test_a_question_without_choices_takes_text(show_dialog, secret, row):
    payload = {"questions": [{"id": "q", "question": "Name?", "isSecret": secret}]}
    _window, dialog, answers, _dismissed = show_dialog(payload)
    entry = next(widget for widget in _walk(dialog.get_extra_child()) if isinstance(widget, Adw.EntryRow))
    assert type(entry) is row and not dialog.get_response_enabled("submit")
    entry.set_text("Maple")
    dialog.emit("response", "submit")
    assert answers == [{"q": {"answers": ["Maple"]}}]


def test_normal_questions_keep_their_select_then_submit_flow(show_dialog):
    payload = _payload()
    payload.pop("presentation")
    _window, dialog, _answers, _dismissed = show_dialog(payload)
    assert any(isinstance(widget, Gtk.CheckButton) for widget in _walk(dialog.get_extra_child()))
    assert dialog.has_response("submit")
