"""Dialog for provider-native user questions and approvals.

Claude's ``AskUserQuestion`` and Codex App Server's
``item/tool/requestUserInput`` share the same basic shape: one
or more questions, optional choices, and an optional free-text answer. The dialog
keeps Claude's historical string callback for a single question without an
``id``.  When every question has a unique ``id`` it instead returns the Codex
answer map::

    {"question_id": {"answers": ["selected answer"]}}

The App Server driver is responsible for wrapping that map in the protocol's
top-level ``{"answers": ...}`` response object.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Callable, TypeAlias

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango  # noqa: E402

from helios.widgets._text import after_frames, reading_view  # noqa: E402


# Allowed responses for the AlertDialog. We map them to our own
# answer-or-cancel API in the response handler.
_RESPONSE_SUBMIT = "submit"
_RESPONSE_CANCEL = "cancel"

QuestionAnswer: TypeAlias = str | dict[str, dict[str, list[str]]]


@dataclass(frozen=True)
class _QuestionSpec:
    question_id: str
    header: str
    question: str
    multi_select: bool
    options: tuple[tuple[str, str], ...]
    allow_other: bool
    is_secret: bool
    preselect_first: bool


@dataclass
class _QuestionControls:
    option_buttons: list[Gtk.CheckButton]
    error_label: Gtk.Label
    other_button: Gtk.CheckButton | None = None
    entry: Adw.EntryRow | None = None


def split_question_batch(
    payload: dict,
) -> tuple[list[dict], Callable[[list[QuestionAnswer]], QuestionAnswer]]:
    """Make single-question payloads and preserve the original answer contract."""
    questions = _normalize_questions(payload)
    if len(questions) < 2:
        return [payload], lambda answers: answers[0]

    rows = [row for row in payload["questions"] if isinstance(row, dict)]
    steps = [
        {
            **payload,
            "questions": [{**row, "id": "step"}],
            "questionProgress": f"Question {index} of {len(rows)}",
            "questionSubmitLabel": "Next" if index < len(rows) else "Submit",
        }
        for index, row in enumerate(rows, 1)
    ]

    def combine(answers: list[QuestionAnswer]) -> QuestionAnswer:
        return _format_answers(questions, [answer["step"]["answers"] for answer in answers])

    return steps, combine


def present_question(
    parent: Gtk.Widget,
    input_payload: dict,
    on_answer: Callable[[QuestionAnswer], None],
    on_dismiss: Callable[[], None],
) -> Adw.Dialog | None:
    """Show one question or approval.

    Choice-less questions are rendered as free-text inputs. ``allowOther``
    can be set on the payload as the default and overridden per question;
    Codex's equivalent ``isOther`` field is accepted as an alias. A question
    without choices always gets a text field, even when ``allowOther`` is
    false, because text is then the only possible answer.
    """
    questions = _normalize_questions(input_payload)
    if len(questions) != 1:
        on_dismiss()
        return None

    question = questions[0]
    presentation = input_payload.get("presentation")
    if not question.multi_select and (
        presentation == "tool-approval" and not question.allow_other and 2 <= len(question.options) <= 4
        or presentation == "plan-review" and question.options
    ):
        return _present_approval(parent, input_payload, question, on_answer, on_dismiss)

    dlg = Adw.AlertDialog.new(question.header, question.question or None)
    dlg.add_response(_RESPONSE_CANCEL, "Cancel")
    dlg.add_response(_RESPONSE_SUBMIT, input_payload.get("questionSubmitLabel", "Submit"))
    dlg.set_response_appearance(_RESPONSE_SUBMIT, Adw.ResponseAppearance.SUGGESTED)
    require_explicit = bool(input_payload.get("requireExplicitChoice"))
    dlg.set_default_response(
        _RESPONSE_CANCEL if require_explicit else _RESPONSE_SUBMIT
    )
    dlg.set_close_response(_RESPONSE_CANCEL)

    body_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    # Room for the list's own outline, which the scroller would cut off.
    for side in ("top", "bottom", "start", "end"):
        getattr(body_box, f"set_margin_{side}")(3)
    progress = input_payload.get("questionProgress")
    if progress:
        label = Gtk.Label(label=progress, xalign=0)
        label.add_css_class("caption")
        label.add_css_class("dim-label")
        body_box.append(label)
    caption = str(input_payload.get("caption") or "").strip()
    if caption:
        why = Gtk.Label(label=caption, xalign=0)
        why.add_css_class("caption")
        why.add_css_class("dim-label")
        why.set_wrap(True)
        body_box.append(why)
    detail = input_payload.get("detail")
    if isinstance(detail, dict) and str(detail.get("text") or "").strip():
        body_box.append(_build_detail(detail))
        # AlertDialog owns its sizing. Calling the inherited Dialog width
        # setter here crashes libadwaita 1.5; approvals use a regular Dialog.
    blocking = input_payload.get("isBlocking")
    if isinstance(blocking, bool):
        state = Gtk.Label(
            label=(
                "Codex is waiting for your answer."
                if blocking
                else "Your answer can guide the current turn."
            ),
            xalign=0,
        )
        state.add_css_class("caption")
        state.add_css_class("dim-label")
        state.set_wrap(True)
        body_box.append(state)

    auto_resolution_ms = _positive_int(input_payload.get("autoResolutionMs"))
    countdown_label: Gtk.Label | None = None
    countdown_source_id = 0
    resolution_deadline = 0.0
    if auto_resolution_ms:
        resolution_deadline = time.monotonic() + (auto_resolution_ms / 1000)
        countdown_label = Gtk.Label(xalign=0)
        countdown_label.add_css_class("caption")
        countdown_label.add_css_class("dim-label")
        countdown_label.set_wrap(True)
        body_box.append(countdown_label)
    controls = _build_question(question, body_box)
    scroller = Gtk.ScrolledWindow()
    scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroller.set_propagate_natural_height(True)
    scroller.set_max_content_height(420)
    scroller.set_child(body_box)
    dlg.set_extra_child(scroller)

    def answers_complete(*_args, reveal: bool = False) -> bool:
        complete = bool(_read_question_answer(question, controls))
        controls.error_label.set_visible(reveal and not complete)
        dlg.set_response_enabled(_RESPONSE_SUBMIT, complete)
        return complete

    for button in (*controls.option_buttons, controls.other_button):
        if button is not None:
            button.connect("toggled", answers_complete)
    if controls.entry is not None:
        controls.entry.connect("changed", answers_complete)
    answers_complete()

    def update_countdown() -> bool:
        nonlocal countdown_source_id
        if countdown_label is None:
            return False
        remaining_ms = max(
            0,
            int((resolution_deadline - time.monotonic()) * 1000),
        )
        countdown_label.set_label(_auto_resolution_text(remaining_ms))
        if remaining_ms <= 0:
            countdown_source_id = 0
            return False
        return True

    if countdown_label is not None:
        update_countdown()
        countdown_source_id = GLib.timeout_add(250, update_countdown)

    def cancel_countdown() -> None:
        nonlocal countdown_source_id
        if countdown_source_id:
            try:
                GLib.source_remove(countdown_source_id)
            except Exception:
                pass
            countdown_source_id = 0

    def on_response(_d, response: str) -> None:
        if response != _RESPONSE_SUBMIT:
            cancel_countdown()
            on_dismiss()
            return

        if not answers_complete(reveal=True):
            # A disabled response should not normally fire, but accessibility
            # or a programmatic response may still reach here. Keep the same
            # dialog open with inline errors; an incomplete answer is never a
            # dismissal and must not become a provider-side cancellation.
            return
        cancel_countdown()
        on_answer(_format_answers(questions, [_read_question_answer(question, controls)]))

    def release() -> None:
        dlg.set_extra_child(None)
        controls.entry = controls.other_button = None

    dlg.connect("response", on_response)
    dlg.connect("closed", _release_when_hidden, release)
    dlg.present(parent)
    return dlg


def _release_when_hidden(dialog: Adw.Dialog, release: Callable[[], None]) -> None:
    """Drop the content once a closed dialog has faded out.

    Its buttons call back into the dialog that owns them, which otherwise
    keeps every answered dialog in memory.
    """
    dialog.connect("unmap", lambda _dialog: GLib.idle_add(release))


def _approval_label(text: str, css: str) -> Gtk.Label:
    # Not selectable: a selectable label takes the focus and shows itself selected.
    label = Gtk.Label(label=text, xalign=0)
    label.set_wrap(True)
    label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    label.set_max_width_chars(80)
    label.add_css_class(css)
    return label


def _fit_approval(dlg: Adw.Dialog, scroller: Gtk.ScrolledWindow, detail: dict, *, plan: bool) -> None:
    """Show a short action whole, with no space to spare. Anything longer scrolls.

    The first height is a guess, so the dialog does not jump while it opens.
    It is corrected as soon as the text has its real size.
    """
    lines = sum(1 + len(line) // 80 for line in str(detail.get("text") or "").splitlines())
    chrome, line_height, most = (260, 28, 680) if plan else (260, 19, 560)
    dlg.set_content_height(min(most, chrome + lines * line_height))

    def grow(adjustment: Gtk.Adjustment) -> None:
        hidden = math.ceil(adjustment.get_upper() - adjustment.get_page_size())
        if hidden > 0 and adjustment.get_page_size() > 1:
            dlg.set_content_height(min(most, dlg.get_content_height() + hidden))

    def trim() -> None:
        needed = scroller.get_child().measure(Gtk.Orientation.VERTICAL, scroller.get_width())[1]
        spare = scroller.get_height() - max(needed, scroller.get_min_content_height())
        if spare > 0:
            dlg.set_content_height(dlg.get_content_height() - spare)

    scroller.get_vadjustment().connect("changed", grow)
    scroller.connect("map", lambda view: after_frames(view, 4, trim))  # settle_height() takes two


def _present_approval(
    parent: Gtk.Widget,
    payload: dict,
    question: _QuestionSpec,
    on_answer: Callable[[QuestionAnswer], None],
    on_dismiss: Callable[[], None],
) -> Adw.Dialog:
    """Keep action details scrollable and consent buttons directly available.

    Approval choices are actions, not a questionnaire. Each button returns
    the original provider answer; neither Enter nor dismissal grants consent.
    Session scope stays outside the scroller beside the consent buttons.

    A plan review names one answer as ``feedback``: its button sits beside the
    text it sends, and typed words never approve anything.
    """
    detail = payload.get("detail")
    detail = detail if isinstance(detail, dict) else {}
    plan = payload.get("presentation") == "plan-review"
    # AlertDialog sizes itself for short prose regardless of content-width.
    # A regular Dialog gives the command useful width and adapts to its parent.
    dlg = Adw.Dialog(title=question.header, content_width=760)
    toolbar = Adw.ToolbarView()
    toolbar.add_top_bar(Adw.HeaderBar())

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    heading, _, prose = question.question.partition("\n\n")
    caption = str(payload.get("caption") or "").strip()
    for text, css in ((heading, "heading"), (prose, "body"), (caption, "caption")):
        if text:
            content.append(_approval_label(text, css))
    if str(detail.get("text") or ""):
        content.append(_build_detail(detail, scrollable=False))

    scroller = Gtk.ScrolledWindow()
    scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroller.set_vexpand(True)
    scroller.set_min_content_height(80)
    scroller.set_child(content)
    # The text gets the focus and no button is the default: the dialog can open
    # while someone types, and their next space or Enter must not answer it.
    scroller.set_focusable(True)
    dlg.set_focus(scroller)
    _fit_approval(dlg, scroller, detail, plan=plan)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    box.set_margin_start(20)
    box.set_margin_end(20)
    box.set_margin_top(12)
    box.set_margin_bottom(20)
    box.append(scroller)
    scope = str(payload.get("grantScope") or "").strip()
    if scope:
        box.append(_approval_label(scope, "caption"))
    handled = False

    def finish(answer: str | None, *, from_closed: bool = False) -> None:
        nonlocal handled
        if handled:
            return
        handled = True
        if not from_closed:
            dlg.close()
        if answer is not None:
            on_answer(_format_answers([question], [[answer]]))
        else:
            on_dismiss()

    feedback = str(payload.get("feedback") or "")
    entry = None
    if feedback:
        entry = Adw.EntryRow(title="What should change?")
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        rows.add_css_class("boxed-list")
        rows.append(entry)
        box.append(rows)

    def on_clicked(_button, answer: str) -> None:
        if entry is None or answer != feedback:
            finish(None if answer == "Deny" and not plan else answer)
            return
        words = entry.get_text().strip()
        while words in dict(question.options):
            words = f"{feedback}: {words}"  # typed words never press a button
        finish(words or feedback)

    def release() -> None:
        nonlocal entry
        dlg.set_child(None)
        entry = None

    def on_closed(_dialog) -> None:
        finish(None, from_closed=True)
        _release_when_hidden(dlg, release)

    # FlowBox wraps complete, direct action buttons when the parent narrows.
    actions = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                          homogeneous=True, column_spacing=8, row_spacing=8)
    actions.add_css_class("helios-approval-actions")
    actions.set_min_children_per_line(1)
    # Two pairs read better than three buttons and a stray one, and a line set
    # for more buttons than there are leaves a gap.
    count = len(question.options) - (feedback in dict(question.options))
    actions.set_max_children_per_line(2 if plan and count == 4 else min(count, 4 if not plan else 3))
    short_labels = payload.get("approvalButtonLabels") or {}
    buttons: dict[str, Gtk.Button] = {}
    dlg._helios_click_cb = on_clicked
    for answer, description in question.options:
        label = short_labels.get(answer, answer) if isinstance(short_labels, dict) else answer
        button = buttons[answer] = Gtk.Button(label=str(label))
        button.connect("clicked", dlg._helios_click_cb, answer)
        if entry is not None and answer == feedback:
            button.set_valign(Gtk.Align.CENTER)
            button.set_tooltip_text(description or None)
            entry.add_suffix(button)
            continue
        button.set_hexpand(True)
        button.add_css_class("pill")
        if answer == payload.get("suggested", "Allow once"):
            button.add_css_class("suggested-action")
        if plan:  # approaches are named by the model, at any length
            button.get_child().set_wrap(True)
            button.get_child().set_justify(Gtk.Justification.CENTER)
            button.set_tooltip_text(description or None)
        actions.append(button)
    if entry is not None:
        def on_typed(_entry) -> None:
            # Approving now would drop the typed words.
            typed = bool(entry.get_text().strip())
            for answer, button in buttons.items():
                button.set_sensitive(answer == feedback or not typed)

        def on_entered(_entry) -> None:
            if entry.get_text().strip():
                on_clicked(None, feedback)

        entry.connect("changed", on_typed)
        entry.connect("entry-activated", on_entered)
    box.append(actions)
    toolbar.set_content(box)
    dlg.set_child(toolbar)
    dlg._helios_closed_cb = on_closed
    dlg.connect("closed", dlg._helios_closed_cb)
    dlg.present(parent)
    return dlg


def _normalize_questions(input_payload: dict) -> list[_QuestionSpec]:
    """Return a sanitized representation of provider questions."""
    if not isinstance(input_payload, dict):
        return []
    raw_questions = input_payload.get("questions") or []
    if not isinstance(raw_questions, list):
        return []

    default_other = input_payload.get("allowOther", True)
    default_preselect = not bool(input_payload.get("requireExplicitChoice"))
    defaults = input_payload.get("defaults")
    if isinstance(defaults, dict) and "allowOther" in defaults:
        default_other = defaults["allowOther"]

    normalized: list[_QuestionSpec] = []
    for raw in raw_questions:
        if not isinstance(raw, dict):
            continue

        options: list[tuple[str, str]] = []
        raw_options = raw.get("options") or []
        if isinstance(raw_options, list):
            for option in raw_options:
                if isinstance(option, str):
                    # A bare string is a labelled choice with no description.
                    # openrouter_driver emits ["Allow once", "Deny"] this way;
                    # dropping them left the tool-approval dialog with zero
                    # options, which flipped allow_other on below and forced the
                    # user to retype the literal that openrouter_driver:414
                    # compares against.
                    option = {"label": option}
                if not isinstance(option, dict):
                    continue
                label = str(option.get("label") or "").strip()
                description = str(option.get("description") or "").strip()
                if label:
                    options.append((label, description))

        if "allowOther" in raw:
            allow_other = bool(raw["allowOther"])
        elif "isOther" in raw:
            allow_other = bool(raw["isOther"])
        else:
            allow_other = bool(default_other)
        if not options:
            allow_other = True

        question_id = raw.get("id")
        normalized.append(
            _QuestionSpec(
                question_id=(
                    str(question_id).strip() if question_id is not None else ""
                ),
                header=str(raw.get("header") or "Question").strip() or "Question",
                question=str(raw.get("question") or "").strip(),
                multi_select=bool(raw.get("multiSelect")),
                options=tuple(options),
                allow_other=allow_other,
                is_secret=bool(raw.get("isSecret")),
                preselect_first=(
                    not bool(raw.get("requireExplicitChoice"))
                    if "requireExplicitChoice" in raw
                    else default_preselect
                ),
            )
        )
    return normalized


def _build_question(
    spec: _QuestionSpec,
    parent_box: Gtk.Box,
) -> _QuestionControls:
    """One native list: a row per choice, then the user's own answer."""
    rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    rows.add_css_class("boxed-list")
    buttons: list[Gtk.CheckButton] = []

    def choice(label: str, description: str) -> Gtk.CheckButton:
        button = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        _set_choice_accessibility(button, label, description)
        if buttons and not spec.multi_select:
            button.set_group(buttons[0])
        return button

    for label, description in spec.options:
        button = choice(label, description)
        # Plain text, because a choice may contain "&" or "<". The row applies
        # that to its labels only once it exists, so the text comes after.
        row = Adw.ActionRow(use_markup=False, activatable_widget=button)
        row.set_title(label)
        row.set_subtitle(description)
        row.add_prefix(button)
        rows.append(row)
        buttons.append(button)
    if buttons and spec.preselect_first and not spec.multi_select:
        buttons[0].set_active(True)

    entry = other = None
    if spec.allow_other:
        entry = (Adw.PasswordEntryRow if spec.is_secret else Adw.EntryRow)(
            title="Other" if buttons else "Your answer", activates_default=True)
        rows.append(entry)
        if buttons:
            other = choice("Other", "Enter your own answer.")
            entry.add_prefix(other)
            entry.connect("changed", lambda *_args: other.set_active(True))

    error = Gtk.Label(label="Choose or enter an answer.", xalign=0)
    error.add_css_class("caption")
    error.add_css_class("error")
    error.set_visible(False)
    parent_box.append(rows)
    parent_box.append(error)
    return _QuestionControls(
        option_buttons=buttons, error_label=error, other_button=other, entry=entry)


def _build_detail(detail: dict, *, scrollable: bool = True) -> Gtk.Widget:
    """What is being approved, in full: a plan (markdown), a diff, or code.

    Approvals used to show a path and nothing else, so a Write or Edit was
    approved blind (2026-09-02 audit, gap 4). GtkSource and the markdown
    renderer are optional here: a plain monospace view is the floor.
    """
    kind = str(detail.get("kind") or "code")
    text = str(detail.get("text") or "")
    title = str(detail.get("title") or "").strip()
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    if title:
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("caption-heading")
        heading.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        heading.set_tooltip_text(title)
        box.append(heading)
    body: Gtk.Widget | None = None
    if kind == "markdown":
        try:
            from helios.widgets.markdown import render_markdown

            body = render_markdown(text)
        except Exception:  # renderer optional, plain text is the floor
            body = None
    elif kind == "diff":
        if title and text.startswith("--- "):
            text = text.split("\n", 2)[-1]  # the heading already names the file
        try:
            from helios.widgets.code_block import CodeBlock

            body = CodeBlock(text, "diff")
        except Exception:
            body = None
    if body is None:
        body = reading_view(text)
        body.set_hexpand(True)
    if not scrollable:
        # In GTK4, a Gtk.TextView inside a Box/Viewport without vexpand
        # collapses to its 2px frame border before line validation completes.
        # Expanding the detail box and view inside the dialog's single outer
        # ScrolledWindow keeps short commands readable and long commands
        # smoothly scrollable without introducing a nested ScrolledWindow.
        box.set_vexpand(True)
        body.set_vexpand(True)
        if kind == "markdown":
            for side in ("top", "bottom", "start", "end"):
                getattr(body, f"set_margin_{side}")(12)
            card = Gtk.Box()
            card.add_css_class("card")
            card.append(body)
            box.append(card)
        else:
            body.add_css_class("frame")
            box.append(body)
        body.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [f"{title or kind} being approved"],
        )
        return box
    scroller = Gtk.ScrolledWindow()
    scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    scroller.set_propagate_natural_height(True)
    scroller.set_max_content_height(320)
    scroller.set_min_content_height(80)
    scroller.add_css_class("frame")
    scroller.set_child(body)
    scroller.update_property(
        [Gtk.AccessibleProperty.LABEL],
        [f"{title or kind} being approved"],
    )
    box.append(scroller)
    return box


def _positive_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    try:
        result = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, result)


def _auto_resolution_text(remaining_ms: int) -> str:
    """Human copy for provider-owned automatic request resolution."""

    if remaining_ms <= 0:
        return "Waiting for Codex to confirm its automatic resolution…"
    seconds = max(1, (remaining_ms + 999) // 1000)
    return f"Codex may resolve this automatically in {seconds}s."


def _read_question_answer(
    spec: _QuestionSpec,
    controls: _QuestionControls,
) -> list[str]:
    selected = [
        label
        for (label, _description), button in zip(
            spec.options,
            controls.option_buttons,
        )
        if button.get_active()
    ]
    if controls.entry is not None and (
        controls.other_button is None or controls.other_button.get_active()
    ):
        text = controls.entry.get_text().strip()
        if text:
            selected.append(text)
    return selected


def _format_answers(
    questions: list[_QuestionSpec],
    answers: list[list[str]],
) -> QuestionAnswer:
    """Format provider-compatible output without depending on GTK state.

    Unique IDs identify the Codex protocol. The returned mapping is the value
    for its top-level ``answers`` field. ID-less inputs retain Claude's string
    result, including a readable multi-question fallback.
    """
    ids = [question.question_id for question in questions]
    if ids and all(ids) and len(set(ids)) == len(ids):
        return {
            question_id: {"answers": list(answer)}
            for question_id, answer in zip(ids, answers)
        }
    if len(answers) == 1:
        return ", ".join(answers[0])
    return "\n".join(
        f"{question.header}: {', '.join(answer)}"
        for question, answer in zip(questions, answers)
    )


def _set_choice_accessibility(
    control: Gtk.Accessible, label: str, description: str
) -> None:
    """Name the actual control, not only its visually adjacent label widget."""
    control.update_property(
        [Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
        [label, description or label],
    )
