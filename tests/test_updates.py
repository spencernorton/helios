"""When the packaged Mac and Windows apps say that a new version is out."""

from __future__ import annotations

import io
import json
import sys
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from helios import desktop
from helios.backend import ui_state, updates


@pytest.fixture(autouse=True)
def packaged_mac(monkeypatch, tmp_path):
    state = ui_state.UiStateStore(tmp_path / "ui-state.json")
    monkeypatch.setattr(updates, "store", lambda: state)
    monkeypatch.setattr(updates, "__version__", "0.132.0")
    monkeypatch.setattr(desktop, "MAC", True)
    monkeypatch.setattr(desktop, "WINDOWS", False)
    monkeypatch.setattr(sys, "_MEIPASS", "/Applications/Helios.app", raising=False)
    return state


def answer(monkeypatch, said) -> None:
    def urlopen(_request, timeout):
        if isinstance(said, Exception):
            raise said
        return io.BytesIO(said)

    monkeypatch.setattr(updates.urllib.request, "urlopen", urlopen)


@pytest.mark.parametrize("tag, told", [
    ("v0.132.1", "0.132.1"), ("v0.133.0", "0.133.0"), ("v1.0.0", "1.0.0"), ("v0.1000.0", "0.1000.0"),
    ("v0.132.0", None), ("v0.131.9", None), ("v0.99.0", None),
])
def test_only_a_newer_version_counts(monkeypatch, tag, told):
    answer(monkeypatch, json.dumps({"tag_name": tag}).encode())
    assert updates.newer_version() == told


@pytest.mark.parametrize("said", [
    urllib.error.URLError("no network"), TimeoutError(), ConnectionResetError(),
    urllib.error.HTTPError(updates.LATEST, 403, "rate limit exceeded", {}, None),
    b"", b"<html>Sign in to this network</html>", b"[]", b"{}", b'{"tag_name": null}', b'{"tag_name": "nightly"}',
])
def test_no_answer_is_silent_and_asked_again_a_day_later(monkeypatch, said):
    answer(monkeypatch, said)
    assert updates.newer_version() is None
    assert not updates.due()


def test_asks_at_most_once_a_day(monkeypatch, packaged_mac):
    answer(monkeypatch, b'{"tag_name": "v0.133.0"}')
    assert updates.due()
    updates.newer_version()
    assert not updates.due()
    packaged_mac.set(updates.CHECKED_KEY, time.time() - 23 * 3600)
    assert not updates.due()
    packaged_mac.set(updates.CHECKED_KEY, time.time() - 25 * 3600)
    assert updates.due()
    packaged_mac.set(updates.CHECKED_KEY, time.time() + 25 * 3600)  # the clock was wrong back then
    assert updates.due()


def test_the_switch_turns_it_off(packaged_mac):
    packaged_mac.set(updates.ENABLED_KEY, False)
    assert not updates.due()


def test_never_on_linux_and_never_from_source(monkeypatch):
    monkeypatch.setattr(desktop, "MAC", False)
    assert not updates.offered() and not updates.due()
    monkeypatch.setattr(desktop, "WINDOWS", True)
    assert updates.due()
    monkeypatch.delattr(sys, "_MEIPASS")
    assert not updates.offered() and not updates.due()


def test_the_request_says_nothing_about_the_person(monkeypatch):
    seen = []

    class GitHub(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, dict(self.headers)))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"tag_name": "v0.133.0"}')

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), GitHub) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        host = f"127.0.0.1:{server.server_port}"
        monkeypatch.setattr(updates, "LATEST", f"http://{host}/latest")
        assert updates.newer_version() == "0.133.0"
    assert seen == [("/latest", {
        "Host": host, "User-Agent": "Helios", "Accept-Encoding": "identity", "Connection": "close"})]
