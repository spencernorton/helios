"""Nobody borrows what the user allowed Helios by opening the Mac app with code of their own."""

import os
from types import SimpleNamespace

import pytest

from helios import own_code

MINE, SHELL = os.getpid(), 1


@pytest.mark.parametrize("args, answers_for_it, refused", [
    (["-ISc", "print(1)"], MINE, True),
    (["-m", "http.server"], MINE, True),
    (["-m", "heliosx"], MINE, True),
    (["-m"], MINE, True),
    (["-m", "helios.browser_mcp", "--bus", "x"], MINE, False),
    (["-ISc", "print(1)"], SHELL, False),
    (["-m", "http.server"], SHELL, False),
])
def test_only_its_own_modules_run_as_helios(monkeypatch, args, answers_for_it, refused):
    system = SimpleNamespace(responsibility_get_pid_responsible_for_pid=lambda _pid: answers_for_it)
    monkeypatch.setattr(own_code.ctypes, "CDLL", lambda _name: system)
    if refused:
        with pytest.raises(SystemExit):
            own_code.check(args)
    else:
        own_code.check(args)
