from __future__ import annotations

import types

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

if not Gtk.init_check():
    pytest.skip("no display available", allow_module_level=True)
Adw.init()

from helios.backend import session_goals as sg  # noqa: E402
from helios.backend.product_brief import ProductBrief  # noqa: E402
from helios.widgets.goal_strip import GoalStrip, present_goal_dialog  # noqa: E402


def test_goal_strip_constructs_and_updates_states():
    strip = GoalStrip()
    assert strip.get_reveal_child() is False

    strip.set_goal(
        sg.GoalState(
            "Finish Goal Mode",
            items=[
                sg.GoalPlanItem("inspect", sg.PLAN_COMPLETED),
                sg.GoalPlanItem("ship", sg.PLAN_PENDING),
            ],
        )
    )
    assert strip.get_reveal_child() is True

    strip.set_goal(sg.GoalState("Paused goal", status=sg.GOAL_PAUSED))
    assert strip.get_reveal_child() is True

    strip.clear_goal()
    assert strip.get_reveal_child() is False


def test_native_goal_overlay_shows_exact_status_and_usage_then_clears():
    strip = GoalStrip()
    strip.set_goal(sg.GoalState("Finish Goal Mode", status=sg.GOAL_BLOCKED))

    strip.set_native_goal(
        {
            "goal": {
                "objective": "Finish Goal Mode",
                "status": "usageLimited",
                "tokensUsed": 12345,
                "tokenBudget": 50000,
                "timeUsedSeconds": 245,
            }
        }
    )

    assert strip._status.get_label() == "usageLimited"
    assert strip._native_usage.get_label() == "12,345/50,000 tokens · 245s"
    assert strip._native_usage.get_visible() is True

    strip.clear_native_goal()
    assert strip._status.get_label() == "Blocked"
    assert strip._native_usage.get_visible() is False


def _descendants(widget: Gtk.Widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from _descendants(child)
        child = child.get_next_sibling()


def _goal_dialog(*items: tuple[str, str], corrections=(), with_work: bool = True):
    """The dialog for this checklist, its rows, and what it saves."""
    window, saved = Adw.Window(), []
    brief = ProductBrief.from_dict({
        "criteria": [{"criterion_id": f"goal-{n}", "text": t} for n, (t, _s) in enumerate(items, 1)],
        "unresolved_corrections": list(corrections),
    })
    present_goal_dialog(
        window,
        sg.GoalState("Tidy the settings", items=[sg.GoalPlanItem(*item) for item in items]),
        saved.append,
        brief=brief if with_work else None,
        on_save_brief=saved.append if with_work else None,
    )
    dialog = window.get_visible_dialog()
    widgets = list(_descendants(dialog))
    return types.SimpleNamespace(
        dialog=dialog,
        saved=saved,
        texts=[w.get_text() for w in widgets if isinstance(w, Gtk.Label)],
        checks=[w for w in widgets if isinstance(w, Gtk.CheckButton)],
        words=[
            w for w in widgets
            if isinstance(w, Gtk.Entry) and w.get_placeholder_text() == "What is wrong with it?"
        ],
        toggles=[
            w for w in widgets
            if isinstance(w, Gtk.ToggleButton) and w.get_tooltip_text() == "Say what is wrong with it"
        ],
    )


def test_saying_what_is_wrong_unticks_the_item_and_goes_out_with_save():
    ui = _goal_dialog(("Labels", sg.PLAN_COMPLETED), ("Scrolling", sg.PLAN_PENDING))
    assert not ui.words[0].get_visible()
    ui.toggles[0].set_active(True)
    assert ui.words[0].get_visible() and ui.checks[0].get_active()
    ui.words[0].set_text("  Too small ")
    assert not ui.checks[0].get_active()
    ui.dialog.emit("response", "cancel")
    assert ui.saved == []
    ui.dialog.emit("response", "save")
    goal, brief = ui.saved
    assert [item.status for item in goal.items] == [sg.PLAN_PENDING, sg.PLAN_PENDING]
    assert brief["corrections"] == [(0, "Labels", "Too small")]


def test_ticking_an_item_takes_back_what_was_wrong_with_it():
    ui = _goal_dialog(("Labels", sg.PLAN_PENDING))
    ui.toggles[0].set_active(True)
    ui.words[0].set_text("Too small")
    ui.checks[0].set_active(True)
    assert not ui.words[0].get_visible()
    ui.dialog.emit("response", "save")
    assert ui.saved[0].items[0].status == sg.PLAN_COMPLETED
    assert ui.saved[1]["corrections"] == []


def test_the_dialog_repeats_what_is_still_to_correct():
    ui = _goal_dialog(
        ("Labels", sg.PLAN_PENDING),
        ("Scrolling", sg.PLAN_PENDING),
        corrections=[
            {"text": "It jumps", "criterion_ids": ["goal-2"]},
            {"text": "It still jumps", "criterion_ids": ["goal-2"]},
        ],
    )
    assert [text for text in ui.texts if text.startswith("To correct")] == ["To correct: It still jumps"]


def test_a_chat_without_a_work_has_nowhere_to_send_corrections():
    ui = _goal_dialog(("Labels", sg.PLAN_PENDING), with_work=False)
    assert ui.toggles == [] and len(ui.checks) == 1
