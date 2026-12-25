from __future__ import annotations

import json
import os

from helios.backend import session_archiver
import helios.backend.projects as P
import helios.backend.session_providers as SP


def _record(role: str, text: str) -> str:
    return json.dumps({
        "type": role,
        "cwd": "/home/user/proj",
        "message": {"role": role, "content": [{"type": "text", "text": text}]},
    })


def _session(tmp_path, *, age_s: int = 10 * 86400):
    proj_dir = tmp_path / "projects" / "-home-user-proj"
    proj_dir.mkdir(parents=True)
    path = proj_dir / "sid12345.jsonl"
    path.write_text("\n".join([
        _record("user", "fix auth"),
        _record("assistant", "changed auth.py"),
    ]) + "\n", encoding="utf-8")
    now = 2_000_000.0
    old = now - age_s
    os.utime(path, (old, old))
    return now, path


def _redirect(monkeypatch, tmp_path):
    monkeypatch.setattr(P, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(session_archiver, "ARCHIVE_ROOT", tmp_path / "archive")
    # HELIOS_STATE_DIR is already redirected to tmp_path by the autouse
    # isolate_state_dir fixture in conftest.py.
    monkeypatch.setattr(
        session_archiver,
        "discover_active_session_ids",
        lambda extra=None: set(extra or ()),
    )
    SP.reload()


def test_archives_old_session_and_writes_memory(monkeypatch, tmp_path):
    _redirect(monkeypatch, tmp_path)
    now, path = _session(tmp_path)
    SP.set_provider("sid12345", "openai")

    report = session_archiver.archive_old_sessions(
        now=now,
        summarizer=lambda _s: "Durable auth finding.",
    )

    assert len(report.archived) == 1
    assert not path.exists()
    assert report.archived[0].archived_to.exists()
    assert report.archived[0].memory_path is not None
    assert "Durable auth finding" in report.archived[0].memory_path.read_text()
    assert SP.provider_for("sid12345") == ""


def test_skips_recent_and_live_sessions(monkeypatch, tmp_path):
    _redirect(monkeypatch, tmp_path)
    now, path = _session(tmp_path, age_s=2 * 86400)
    report = session_archiver.archive_old_sessions(now=now)
    assert report.archived == []
    assert path.exists()

    os.utime(path, (now - 10 * 86400, now - 10 * 86400))
    report = session_archiver.archive_old_sessions(now=now, live_ids={"sid12345"})
    assert report.archived == []
    assert report.skipped_live == 1
    assert path.exists()


def test_a_chat_of_claudes_own_app_stays_where_that_app_finds_it(monkeypatch, tmp_path):
    _redirect(monkeypatch, tmp_path)
    now, path = _session(tmp_path)
    for made_with, stays in (("claude-desktop", True), ("cli", False)):
        path.write_text(json.dumps({**json.loads(_record("user", "fix auth")), "entrypoint": made_with}) + "\n")
        os.utime(path, (now - 10 * 86400, now - 10 * 86400))
        session_archiver.session_origin._entrypoint_cache.clear()
        assert bool(session_archiver.archive_old_sessions(now=now).archived) is not stays
        assert path.exists() is stays


def test_automatic_archival_writes_no_summary(monkeypatch, tmp_path):
    _redirect(monkeypatch, tmp_path)
    now, path = _session(tmp_path)
    report = session_archiver.archive_old_sessions(now=now)
    assert len(report.archived) == 1
    assert report.archived[0].memory_path is None
    assert not path.exists()


def test_no_memory_written_when_summary_empty(monkeypatch, tmp_path):
    _redirect(monkeypatch, tmp_path)
    now, path = _session(tmp_path)
    report = session_archiver.archive_old_sessions(now=now, summarizer=lambda _s: "")
    assert len(report.archived) == 1
    assert report.archived[0].memory_path is None
    assert not path.exists()
