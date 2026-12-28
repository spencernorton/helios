"""What Helios does differently on each desktop, without GTK."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from helios import desktop
from helios.backend.process.env_scrub import scrubbed_child_env

_the_real_trash = desktop.trash  # conftest.py puts another in its place


def test_agents_do_not_inherit_the_libraries_the_app_carries(monkeypatch, tmp_path):
    bundle, own = str(tmp_path / "Helios"), str(tmp_path / "share")
    monkeypatch.setattr(sys, "_MEIPASS", bundle, raising=False)
    monkeypatch.setenv("GI_TYPELIB_PATH", os.path.join(bundle, "typelibs"))
    monkeypatch.setenv("XDG_DATA_DIRS", os.pathsep.join([os.path.join(bundle, "share"), own]))
    env = scrubbed_child_env()
    assert "GI_TYPELIB_PATH" not in env
    assert env["XDG_DATA_DIRS"] == own


@pytest.mark.skipif(not desktop.MAC, reason="Only the Finder starts apps without the login PATH")
@pytest.mark.parametrize("opened_by_a_script", [False, True])
def test_an_app_opened_from_the_finder_finds_what_a_terminal_finds(monkeypatch, tmp_path, opened_by_a_script):
    shell = tmp_path / "shell"
    shell.write_text('#!/bin/sh\necho "Welcome back"\nPATH=/chosen/by/profile:/usr/bin\neval "$2"\n')
    shell.chmod(0o755)
    monkeypatch.delenv("SHLVL", raising=False)
    if opened_by_a_script:  # "open" hands on its environment, and launchd starts the app
        monkeypatch.setenv("SHLVL", "1")
        monkeypatch.setattr(os, "getppid", lambda: 1)
    monkeypatch.setenv("SHELL", str(shell))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    desktop.adopt_login_path()
    assert os.environ["PATH"].split(":")[:3] == ["/chosen/by/profile", "/usr/bin", "/opt/homebrew/bin"]


@pytest.mark.skipif(not desktop.MAC, reason="Only the Finder starts apps without the login PATH")
def test_started_from_a_shell_helios_keeps_the_path_of_that_shell(monkeypatch):
    monkeypatch.setenv("SHLVL", "1")
    monkeypatch.setattr(os, "getppid", lambda: 500)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    desktop.adopt_login_path()
    assert os.environ["PATH"] == "/usr/bin:/bin"


def test_a_terminal_command_survives_spaces_and_quotes(tmp_path):
    folder = tmp_path / "it's a folder"
    folder.mkdir()
    code = "import sys; print(sys.argv[1])"
    line = desktop.in_turn(desktop.command_line(sys.executable, "-c", code, str(folder)), "echo done")
    if desktop.WINDOWS:
        script = tmp_path / "run.cmd"
        script.write_text("@echo off\n" + line, encoding="utf-8")
        argv = ["cmd.exe", "/c", str(script)]
    else:
        argv = ["bash", "-c", line]
    said = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=True).stdout.split("\n")
    assert [text.strip() for text in said[:2]] == [str(folder), "done"]


def test_dates_are_written_only_in_ways_that_windows_knows():
    source = Path(desktop.__file__).parent
    assert not [path.name for path in source.rglob("*.py") if re.search(r"%-[dmyHIMSj]", path.read_text("utf-8"))]


def test_a_program_from_npm_starts_without_cmd(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop, "WINDOWS", True)
    (tmp_path / "node.exe").touch(0o755)

    def shim(last: str) -> str:
        (tmp_path / "agent.cmd").write_text(f"@ECHO off\nSETLOCAL\n{last}\n")
        (tmp_path / "agent.cmd").chmod(0o755)
        return str(tmp_path / "agent.cmd")

    text = 'first\nsecond "&calc&" %PATH%'
    folder = os.path.join(tmp_path, "")
    script = shim('endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & '
                  '"%_prog%" --old "%dp0%\\node_modules\\a b\\cli.js" %*')
    assert desktop.direct([script, text]) == [
        f"{folder}node.exe", "--old", f"{folder}\\node_modules\\a b\\cli.js", text]
    assert desktop.direct([shim(f'"{sys.executable}"   %*'), text]) == [sys.executable, text]
    # Another way to write one, which only cmd.exe understands.
    unknown = shim("run-tool %~n0 %*")
    assert desktop.direct([unknown, "--version"]) == [unknown, "--version"]
    with pytest.raises(OSError, match="which program"):
        desktop.direct([unknown, text])


def test_text_keeps_its_line_endings(tmp_path):
    note = tmp_path / "note.txt"
    note.write_text("one\ntwo\n")
    with open(note, "a") as handle:
        handle.write("three\n")
    assert note.read_bytes() == b"one\ntwo\nthree\n"
    echo = "import sys; print(sys.stdin.buffer.read())"
    said = subprocess.run([sys.executable, "-c", echo], input="one\ntwo\n", capture_output=True, text=True, check=True)
    assert said.stdout.strip() == r"b'one\ntwo\n'"


def test_a_link_is_not_followed_where_that_was_asked_for(tmp_path):
    (tmp_path / "secret").write_text("secret")
    (tmp_path / "link").symlink_to(tmp_path / "secret")
    with pytest.raises(OSError):
        os.open(tmp_path / "link", os.O_RDONLY | os.O_NOFOLLOW)
    os.close(os.open(tmp_path / "secret", os.O_RDONLY | os.O_NOFOLLOW))


def test_a_file_can_be_replaced_while_someone_reads_it(tmp_path):
    (tmp_path / "old").write_text("old")
    (tmp_path / "new").write_text("new")
    reader = open(tmp_path / "old")
    threading.Timer(0.05, reader.close).start()
    os.replace(tmp_path / "new", tmp_path / "old")
    assert (tmp_path / "old").read_text() == "new"


@pytest.mark.parametrize(("path", "label"), [
    (os.path.join(os.sep, "home", "alice", "Projects", "sprout"), os.path.join("Projects", "sprout")),
    (os.sep + "srv", os.sep + "srv"), (os.sep, os.sep), ("", "(root)"),
])
def test_a_folder_is_labelled_by_its_last_two_names(path, label):
    assert desktop.short_path(path) == label


@pytest.mark.skipif(not desktop.WINDOWS, reason="Elsewhere the system runs the message bus")
def test_a_message_bus_that_never_answers_does_not_keep_helios_from_opening():
    code = ("from gi.repository import Gio; from helios.windows import join_bus; "
            "app = Gio.Application(application_id='com.example.HeliosBus'); join_bus(app); "
            "print(app.get_is_registered(), app.get_dbus_connection())")
    began = time.monotonic()
    with socket.create_server(("127.0.0.1", 0)) as bus:  # takes the connection and says nothing
        helios = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
            env={**os.environ, "PYTHONPATH": str(Path(desktop.__file__).parents[1]),
                 "DBUS_SESSION_BUS_ADDRESS": f"tcp:host=127.0.0.1,port={bus.getsockname()[1]}"})
    assert helios.stdout.split() == ["True", "None"], helios.stderr
    assert time.monotonic() - began >= 5, "it was turned away at once, so nothing was tested"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such limit")
@pytest.mark.parametrize("before", [256, 1 << 20])
def test_a_mac_app_may_keep_the_files_that_macos_plans_for_open(monkeypatch, before):
    import resource

    given = []
    monkeypatch.setattr(desktop, "MAC", True)
    monkeypatch.setattr(resource, "getrlimit", lambda _what: (before, 1 << 62))
    monkeypatch.setattr(resource, "setrlimit", lambda _what, limits: given.append(limits[0]))
    desktop.set_file_limit()
    assert given == [10240]


@pytest.mark.skipif(desktop.MAC, reason="The trash there is the user's own, whatever HOME says")
def test_the_trash_takes_files_and_folders_and_says_when_it_cannot(tmp_path):
    pytest.importorskip("gi")
    chat, folder = tmp_path / "chat.jsonl", tmp_path / "chat"
    chat.write_text("{}")
    folder.mkdir()
    (folder / "output.txt").write_text("x")
    for path in (chat, folder):
        _the_real_trash(path)
        assert not path.exists()
    with pytest.raises(OSError):
        _the_real_trash(chat)
