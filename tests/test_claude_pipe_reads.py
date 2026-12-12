"""A malformed CLI record must not strand the following reply or block stderr."""

import pytest

gi = pytest.importorskip("gi")
from gi.repository import Gio, GLib

from helios.backend.process import cli_driver


def _stream(data):
    return Gio.DataInputStream.new(Gio.MemoryInputStream.new_from_data(data, None))


def _drain():
    context = GLib.MainContext.default()
    for _ in range(500):
        if not context.iteration(False):
            break


@pytest.mark.parametrize("debug", [False, True])
def test_stdout_keeps_reading_after_bad_frames(monkeypatch, debug):
    driver = cli_driver.ClaudeCliDriver(cwd="/example")
    driver._stdout = _stream(
        b"[]\n" + b"[" * 2000 + b"]" * 2000 + b"\n" +
        b"\xff\n" * 24 + b'{"type":"result","subtype":"success"}\n'
    )
    seen = []
    monkeypatch.setattr(cli_driver, "_HELIOS_DEBUG", debug)
    driver._dispatch_record = seen.append
    driver._read_next_stdout_line()
    _drain()
    assert seen == [{"type": "result", "subtype": "success"}]


def test_bad_stderr_line_does_not_stop_draining_the_pipe():
    driver = cli_driver.ClaudeCliDriver(cwd="/example")
    driver._stderr = _stream(b"\xff\nError: second line\n")
    errors = []
    driver.connect("error", lambda _d, message: errors.append(message))
    driver._read_next_stderr_line()
    _drain()
    assert errors == ["stderr: Error: second line"]
