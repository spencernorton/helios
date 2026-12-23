"""Process facts on macOS and Windows. The result of ``descendants`` gets signalled."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from helios.backend.process import host

if not host.NATIVE:
    pytest.skip("Linux reads /proc", allow_module_level=True)

_SLEEP = "import time; time.sleep(20)"


def test_a_made_up_or_foreign_root_never_matches():
    me = host.identity(os.getpid())
    # 1 is the serial of the system's first process, which started everything.
    assert host.descendants([(os.getpid(), 1), (999_999, 0), (1, 1)]) == set()
    # Helios started nothing here, and nothing it started may include Helios.
    assert os.getpid() not in host.descendants([(me[1], host.identity(me[1])[4])])


def test_a_child_is_found_after_the_process_between_has_gone():
    script = (
        "import subprocess, sys; "
        f"print(subprocess.Popen([sys.executable, '-c', {_SLEEP!r}], stdout=subprocess.DEVNULL).pid, flush=True); "
        "sys.stdin.read()"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    child = int(parent.stdout.readline())
    root = (parent.pid, host.identity(parent.pid)[4])
    try:
        assert child in host.descendants([root])
        parent.communicate()
        assert child in host.descendants([root])
    finally:
        os.kill(child, 9)


def test_the_environment_tells_ours_from_not_ours():
    proc = subprocess.Popen([sys.executable, "-c", _SLEEP], env={**os.environ, "HELIOS_X": "1"})
    try:
        deadline = time.monotonic() + 10
        while host.has_env(proc.pid, "HELIOS_X=1") is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert host.has_env(proc.pid, "HELIOS_X=1") is True
        assert host.has_env(proc.pid, "HELIOS_X=2") is False
        assert _SLEEP in host.argv(proc.pid)
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.skipif(sys.platform != "win32", reason="npm installs a .cmd file only on Windows")
def test_a_cmd_file_gets_every_argument_as_it_is(tmp_path):
    (tmp_path / "say.py").write_text("import json, sys; print(json.dumps(sys.argv[1:]))")
    agent = tmp_path / "agent.cmd"
    agent.write_text(f'@"{sys.executable}" "%~dp0say.py" %*\n')
    given = ["first\nsecond", '{"a": "b & c"}', '"&echo hello&"', "%PATH%", "^", "C:\\a b\\", ""]
    said = subprocess.run([str(agent), *given], capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(said.stdout) == given


@pytest.mark.skipif(sys.platform != "win32", reason="npm installs a .cmd file only on Windows")
def test_stopping_a_cmd_file_stops_the_program_it_started(tmp_path):
    agent = tmp_path / "agent.cmd"
    code = "import os, time; print(os.getpid(), flush=True); time.sleep(20)"
    agent.write_text(f'@"{sys.executable}" -c "{code}"\n')
    proc = subprocess.Popen([str(agent)], stdout=subprocess.PIPE, text=True, start_new_session=True)
    program = int(proc.stdout.readline())
    assert program != proc.pid
    proc.terminate()
    proc.wait(5)
    deadline = time.monotonic() + 5
    while host.exists(program) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not host.exists(program)
