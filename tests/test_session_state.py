"""Tests for sidebar status derivation — the working/ready/idle/awaiting logic.

The subtle part is that claude in stream-json mode never writes a `result`
record to the .jsonl, so a finished turn ends on an assistant message. We tell
"working" from "ready" by the assistant's final content block (tool_use vs
text) and by whether a live process is bound. These tests pin that.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from helios.backend import session_state as ss
from helios.backend.projects import Project, Session


def _write(tmp_path: Path, records: list[dict]) -> Path:
    p = tmp_path / "sess.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return p


def _session(path: Path) -> Session:
    proj = Project(dirname="-x", cwd="/x", path=path.parent)
    return Session(project=proj, session_id="sess", path=path, mtime=0.0, size=path.stat().st_size)


def _assistant(blocks: list[dict]) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": blocks},
            "timestamp": "2026-06-09T00:00:00Z"}


def _user_text(text: str) -> dict:
    return {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


# ── _assistant_ends_with_tool_use ────────────────────────────────────────

def test_ends_with_tool_use_true():
    assert ss._assistant_ends_with_tool_use(
        [{"type": "text", "text": "hi"}, {"type": "tool_use", "name": "Bash"}]
    ) is True


def test_ends_with_tool_use_false_on_text_final():
    assert ss._assistant_ends_with_tool_use(
        [{"type": "tool_use", "name": "Bash"}, {"type": "text", "text": "done"}]
    ) is False


def test_ends_with_tool_use_handles_garbage():
    assert ss._assistant_ends_with_tool_use(None) is False
    assert ss._assistant_ends_with_tool_use("nope") is False
    assert ss._assistant_ends_with_tool_use([]) is False


# ── classification: bound (process alive) vs unbound ─────────────────────

def test_text_final_unbound_is_idle(tmp_path):
    p = _write(tmp_path, [_assistant([{"type": "text", "text": "answer"}])])
    assert ss.status_for(_session(p), set()).state == ss.STATE_IDLE


def test_text_final_bound_is_ready(tmp_path):
    p = _write(tmp_path, [_assistant([{"type": "text", "text": "answer"}])])
    assert ss.status_for(_session(p), {"sess"}).state == ss.STATE_READY


def test_tool_use_final_bound_is_working(tmp_path):
    p = _write(tmp_path, [_assistant([{"type": "tool_use", "name": "Bash"}])])
    assert ss.status_for(_session(p), {"sess"}).state == ss.STATE_WORKING


def test_tool_use_final_unbound_is_idle(tmp_path):
    # process gone after a dangling tool_use -> nothing pending from the user
    p = _write(tmp_path, [_assistant([{"type": "tool_use", "name": "Bash"}])])
    assert ss.status_for(_session(p), set()).state == ss.STATE_IDLE


def test_trailing_user_unbound_is_awaiting(tmp_path):
    p = _write(tmp_path, [_assistant([{"type": "text", "text": "a"}]), _user_text("next?")])
    assert ss.status_for(_session(p), set()).state == ss.STATE_AWAITING


def test_trailing_user_bound_is_working(tmp_path):
    p = _write(tmp_path, [_assistant([{"type": "text", "text": "a"}]), _user_text("next?")])
    assert ss.status_for(_session(p), {"sess"}).state == ss.STATE_WORKING


def test_clean_result_unbound_idle_bound_ready(tmp_path):
    recs = [_assistant([{"type": "text", "text": "a"}]),
            {"type": "result", "subtype": "success"}]
    p = _write(tmp_path, recs)
    assert ss.status_for(_session(p), set()).state == ss.STATE_IDLE
    assert ss.status_for(_session(p), {"sess"}).state == ss.STATE_READY


def test_errored_result_is_errored_regardless_of_binding(tmp_path):
    p = _write(tmp_path, [{"type": "result", "subtype": "error", "is_error": True}])
    assert ss.status_for(_session(p), set()).state == ss.STATE_ERRORED
    assert ss.status_for(_session(p), {"sess"}).state == ss.STATE_ERRORED


def test_empty_transcript(tmp_path):
    p = tmp_path / "sess.jsonl"
    p.write_text("", encoding="utf-8")
    assert ss.status_for(_session(p), set()).state == ss.STATE_IDLE
    assert ss.status_for(_session(p), {"sess"}).state == ss.STATE_WORKING


def test_active_alias_is_working():
    assert ss.STATE_ACTIVE == ss.STATE_WORKING


def test_tail_cache_follows_binding_and_file_replacement(tmp_path, monkeypatch):
    import os

    path = _write(tmp_path, [_user_text("hello")])
    session = _session(path)
    reads = []
    original = ss._read_tail_records

    def read(*args, **kwargs):
        reads.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(ss, "_read_tail_records", read)
    for _ in range(2):
        assert ss.status_for(session, set()).state == ss.STATE_AWAITING
    assert len(reads) == 1
    assert ss.status_for(session, {"sess"}).state == ss.STATE_WORKING
    replacement = tmp_path / "next"
    st = path.stat()
    replacement.write_text('{"type":"result"}'.ljust(st.st_size - 1) + "\n")
    os.utime(replacement, ns=(st.st_atime_ns, st.st_mtime_ns))
    replacement.replace(path)
    assert ss.status_for(session, {"sess"}).state == ss.STATE_READY


def test_tail_cache_retries_a_read_failure(tmp_path, monkeypatch):
    session = _session(_write(tmp_path, [_user_text("hello")]))
    with monkeypatch.context() as patch:
        def unavailable(*args, **kwargs):
            raise OSError("temporarily unreadable")
        patch.setattr(ss, "_read_tail_records", unavailable)
        assert ss.status_for(session, set()).state == ss.STATE_IDLE
    assert ss.status_for(session, set()).state == ss.STATE_AWAITING


def test_bad_envelopes_do_not_mask_the_last_valid_record(tmp_path):
    path = _write(tmp_path, [
        _user_text("go"),
        {"type": "assistant", "message": "bad envelope"},
        {"type": "user", "message": 123},
    ])
    assert ss.status_for(_session(path), set()).state == ss.STATE_AWAITING
    assert ss.context_fill_for(_session(path)) == 0


@pytest.fixture
def claude(tmp_path, monkeypatch):
    """The process id of a ``claude`` that got no arguments naming its chat."""
    monkeypatch.setattr(ss, "CLAUDE_HOME", tmp_path)
    (tmp_path / "sessions").mkdir()
    if ss.host.NATIVE:  # macOS kills copies of its programs, so the tests play Claude
        monkeypatch.setattr(ss.host, "pids", lambda: [os.getpid()])
        monkeypatch.setattr(ss, "_is_claude", lambda _exe: True)
        yield os.getpid()
        return
    program = shutil.copy(shutil.which("sleep"), tmp_path / "claude")
    with subprocess.Popen([program, "60"]) as running:
        yield running.pid
        running.kill()


@pytest.mark.parametrize("record, found", [
    ('{"sessionId": "open-in-claude"}', {"open-in-claude"}),
    ('{"sessionId": 7}', set()), ("[]", set()), ("{", set()), (None, set()),
])
def test_a_chat_open_in_claudes_own_app_counts_as_running(tmp_path, claude, record, found):
    if record is not None:
        (tmp_path / "sessions" / f"{claude}.json").write_text(record)
    (tmp_path / "sessions" / "1.json").write_text('{"sessionId": "no-longer-open"}')
    assert ss.DEFAULT_ACTIVE_PROBE.detect() >= found
    assert not ss.DEFAULT_ACTIVE_PROBE.detect() & {"no-longer-open", 7}
