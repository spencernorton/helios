"""When a Mac stays awake, and the number on the Dock icon."""

import sys
from types import SimpleNamespace

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from helios import main_window  # noqa: E402
from helios.main_window import MainWindow  # noqa: E402


@pytest.fixture
def mac(monkeypatch):
    told = SimpleNamespace(awake=None, badge=None)
    stand_in = SimpleNamespace(stay_awake=lambda working: setattr(told, "awake", working),
                               badge=lambda count: setattr(told, "badge", count))
    monkeypatch.setattr(main_window, "MAC", True)
    monkeypatch.setitem(sys.modules, "helios.mac", stand_in)
    monkeypatch.setattr(sys.modules["helios"], "mac", stand_in, raising=False)
    return told


class driver:
    is_running = True

    def __init__(self, session, *, busy=True, background=False):
        self.session_id, self.is_busy, self.has_background_work = session, busy, background


def window(*drivers, queue=(), shown=None):
    return SimpleNamespace(
        _destroyed=False, _question_queue=[(drv, {}, "t") for drv in queue],
        _question_active_key=(shown, "t") if shown else None, _notified_question_sids=set(), _sessions=None,
        _projects_run=SimpleNamespace(tick=lambda: None, asking=lambda *_: None), _check_quiet_turn=lambda *_: None,
        _driver_manager=SimpleNamespace(reap_idle=lambda: None, drivers_for_shutdown=lambda: drivers))


def test_a_mac_stays_awake_only_for_a_chat_that_works(mac):
    works, asks, serves = driver("a"), driver("b"), driver("c", busy=False, background=True)
    for drivers, given, awake in (
        ((works, asks, serves), {"queue": [asks]}, True),
        ((asks, serves), {"queue": [asks]}, False),
        ((asks,), {"shown": asks}, False),
        ((serves,), {}, False),
        ((), {}, False),
    ):
        MainWindow._reap_idle_drivers(window(*drivers, **given))
        assert mac.awake is awake


def test_the_dock_counts_each_chat_once(mac):
    one, two = driver("a"), driver("b")
    for given, count in (({"queue": [one, one, two]}, 2), ({"queue": [one], "shown": one}, 1), ({"shown": two}, 1), ({}, 0)):
        MainWindow._sync_pending_question_indicators(window(**given))
        assert mac.badge == count
