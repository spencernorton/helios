"""MainWindow adapter seam for causal Codex Agent Dock projection."""

from __future__ import annotations

import types

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
try:
    gi.require_version("GtkSource", "5")
except ValueError:
    pytest.skip("GtkSource 5 unavailable", allow_module_level=True)

from helios import main_window as main_window_module  # noqa: E402
from helios.backend.agent_activity import AgentActivityModel, AgentActivityScope  # noqa: E402
from helios.main_window import MainWindow  # noqa: E402


class _Driver:
    provider = "openai"

    def __init__(self) -> None:
        self.session_id = "root-thread"
        self._helios_work_id = "work-one"
        self.observed_agent_root_turn_id = "turn-one"
        self.snapshot = {"child": {"status": "running", "name": "Reviewer"}}

    def observed_agent_snapshot(self):
        return dict(self.snapshot)


class _Sink:
    def __init__(self) -> None:
        self.snapshots = []

    def set_snapshot(self, snapshot) -> None:
        self.snapshots.append(snapshot)


def _window(driver: _Driver):
    dock = _Sink()
    window = types.SimpleNamespace(
        _destroyed=False,
        _drv_is_current=lambda candidate: candidate is driver,
        _agent_activity=AgentActivityModel(),
        _agent_dock=dock,
    )
    return window, dock


def test_codex_snapshot_reaches_the_dock(monkeypatch) -> None:
    monkeypatch.setattr(main_window_module, "CodexAppServerDriver", _Driver)
    driver = _Driver()
    window, dock = _window(driver)

    MainWindow._on_native_agents_updated(window, driver, driver.snapshot)

    latest = dock.snapshots[-1]
    assert [item.actor_id for item in latest.activities] == ["child"]


def test_background_driver_snapshot_never_changes_visible_dock(monkeypatch) -> None:
    monkeypatch.setattr(main_window_module, "CodexAppServerDriver", _Driver)
    current = _Driver()
    background = _Driver()
    background.session_id = "background-root"
    window, dock = _window(current)

    MainWindow._on_native_agents_updated(window, background, background.snapshot)

    assert dock.snapshots == []


def test_new_root_turn_clears_old_projection_before_activity(monkeypatch) -> None:
    monkeypatch.setattr(main_window_module, "CodexAppServerDriver", _Driver)
    driver = _Driver()
    window, dock = _window(driver)
    MainWindow._on_native_agents_updated(window, driver, driver.snapshot)

    driver.observed_agent_root_turn_id = "turn-two"
    MainWindow._on_native_turn_status(
        window,
        driver,
        {"status": "inProgress", "turnId": "turn-two"},
    )

    assert dock.snapshots[-1].scope.root_turn_id == "turn-two"
    assert dock.snapshots[-1].activities == ()


def test_live_driver_rebind_reprojects_only_its_current_snapshot(monkeypatch) -> None:
    monkeypatch.setattr(main_window_module, "CodexAppServerDriver", _Driver)
    driver = _Driver()
    window, dock = _window(driver)

    MainWindow._sync_visible_agent_activity(window, driver)

    assert [item.actor_id for item in dock.snapshots[-1].activities] == ["child"]


def test_missing_work_identity_hides_unowned_provider_activity(monkeypatch) -> None:
    monkeypatch.setattr(main_window_module, "CodexAppServerDriver", _Driver)
    driver = _Driver()
    window, dock = _window(driver)
    MainWindow._on_native_agents_updated(window, driver, driver.snapshot)
    driver._helios_work_id = ""

    MainWindow._on_native_agents_updated(window, driver, driver.snapshot)

    assert dock.snapshots[-1].scope is None
    assert dock.snapshots[-1].activities == ()


def test_a_background_fan_out_is_said_on_its_row(monkeypatch) -> None:
    """Audit gap 17: a non-visible Work's subagents used to be invisible."""
    monkeypatch.setattr(main_window_module, "CodexAppServerDriver", _Driver)
    driver = _Driver()
    window, dock = _window(driver)
    pushed: list[tuple[str, str]] = []
    window._drv_is_current = lambda candidate: False
    window._push_background_activity = lambda drv, state, detail: pushed.append((state, detail))

    MainWindow._on_native_agents_updated(
        window,
        driver,
        {"a": {"status": "running"}, "b": {"status": "complete"}, "c": {"status": "starting"}},
    )

    assert pushed == [("agent", "2 subagents running")]
    assert dock.snapshots == [], "a background driver never paints the visible dock"


def test_a_finished_background_fan_out_clears_its_caption(monkeypatch) -> None:
    monkeypatch.setattr(main_window_module, "CodexAppServerDriver", _Driver)
    driver = _Driver()
    window, dock = _window(driver)
    pushed: list[tuple[str, str]] = []
    window._drv_is_current = lambda candidate: False
    window._push_background_activity = lambda drv, state, detail: pushed.append((state, detail))

    MainWindow._on_native_agents_updated(window, driver, {"a": {"status": "running"}})
    MainWindow._on_native_agents_updated(window, driver, {"a": {"status": "complete"}})
    # A second all-terminal snapshot must not keep re-pushing.
    MainWindow._on_native_agents_updated(window, driver, {"a": {"status": "complete"}})

    assert pushed == [("agent", "1 subagent running"), ("idle", "")]


# ── Reset, rebind and turn start ─────────────────────────────────────────
#
# These paths once returned before touching the dock, while
# `_on_native_agents_updated` kept painting it. One chat's subagents then stayed
# on screen in every chat opened after it, including a brand-new one.


def _bound_window(driver):
    dock = _Sink()
    window = types.SimpleNamespace(
        _destroyed=False,
        _driver=driver,
        _drv_is_current=lambda candidate: candidate is window._driver,
        _agent_activity=AgentActivityModel(),
        _agent_dock=dock,
        _goal_strip=types.SimpleNamespace(clear_native_goal=lambda: None),
        _clear_busy_ui=lambda: None,
        _sync_effort_sensitivity=lambda: None,
        _sync_execution_control=lambda: None,
    )

    def bind_current(candidate) -> None:
        window._driver = candidate

    window._driver_manager = types.SimpleNamespace(bind_current=bind_current)
    return window, dock


def test_a_new_chat_does_not_show_the_previous_chats_agents(monkeypatch) -> None:
    monkeypatch.setattr(main_window_module, "CodexAppServerDriver", _Driver)
    previous = _Driver()
    window, dock = _bound_window(previous)
    MainWindow._on_native_agents_updated(window, previous, previous.snapshot)
    assert [item.actor_id for item in dock.snapshots[-1].activities] == ["child"]

    # `_show_fresh_chat_ui` unbinds the visible driver exactly like this.
    MainWindow._bind_visible_driver(window, None)

    assert dock.snapshots[-1].activities == (), (
        "the fresh chat kept the previous chat's subagents on screen"
    )


def test_switching_chats_shows_only_the_new_chats_agents(monkeypatch) -> None:
    monkeypatch.setattr(main_window_module, "CodexAppServerDriver", _Driver)
    first = _Driver()
    second = _Driver()
    second.session_id = "second-root"
    second._helios_work_id = "work-two"
    second.snapshot = {"other": {"status": "running", "name": "Tester"}}
    window, dock = _bound_window(first)
    MainWindow._on_native_agents_updated(window, first, first.snapshot)

    # What both `_bind_visible_driver` and `_on_session_selected` run when a
    # sidebar click lands on a chat whose driver is still live.
    window._driver = second
    MainWindow._sync_visible_agent_activity(window, second)

    assert [item.actor_id for item in dock.snapshots[-1].activities] == ["other"]
    assert dock.snapshots[-1].scope.work_id == "work-two"


def test_a_new_root_turn_clears_the_last_turns_agents(monkeypatch) -> None:
    monkeypatch.setattr(main_window_module, "CodexAppServerDriver", _Driver)
    driver = _Driver()
    window, dock = _bound_window(driver)
    MainWindow._on_native_agents_updated(window, driver, driver.snapshot)

    driver.observed_agent_root_turn_id = "turn-two"
    MainWindow._on_native_turn_status(
        window,
        driver,
        {"status": "inProgress", "turnId": "turn-two"},
    )

    assert dock.snapshots[-1].scope.root_turn_id == "turn-two"
    assert dock.snapshots[-1].activities == ()


def test_an_unowned_snapshot_clears_the_dock(monkeypatch) -> None:
    monkeypatch.setattr(main_window_module, "CodexAppServerDriver", _Driver)
    driver = _Driver()
    window, dock = _bound_window(driver)
    MainWindow._on_native_agents_updated(window, driver, driver.snapshot)
    driver._helios_work_id = ""

    MainWindow._on_native_agents_updated(window, driver, driver.snapshot)

    assert dock.snapshots[-1].activities == ()


@pytest.mark.parametrize(("provider", "still_there"), [
    ("claude", True), ("claude", False), ("muse", True), ("muse", False)])
def test_words_for_an_agent_are_sent_or_kept(monkeypatch, provider, still_there) -> None:
    driver = types.SimpleNamespace()
    if provider == "claude":
        driver.relay_to_agent = lambda actor_id, text: f"{actor_id}: {text}" if still_there else ""
    else:
        driver.message_agent = lambda actor_id, text: still_there
    window, _dock = _window(driver)
    did: list = []
    window._driver, window._composer = driver, object()
    scope = AgentActivityScope("anthropic", "work", "turn", "root")
    window._agent_activity.begin_scope(scope)
    window._agent_activity.observe(scope, {"a1": {"status": "working", "name": "Explorer"}})
    window._on_composer_send = lambda _composer, text: did.append(("sent", text))
    window._transcript = types.SimpleNamespace(append_notice=lambda title, text, _kind, role: did.append((title, text, role)))
    window._restore_blocked_execution_send = lambda text: did.append(("kept", text))
    window._toast = lambda *_args: None
    monkeypatch.setattr(
        main_window_module, "ask_agent_message", lambda _parent, _name, _note, send: send("Skip the tests"))
    MainWindow._on_agent_message_requested(window, "a1")
    assert did == [
        ("kept", "Skip the tests") if not still_there
        else ("sent", "a1: Skip the tests") if provider == "claude"
        else ("Message to Explorer", "Skip the tests", "user")]
