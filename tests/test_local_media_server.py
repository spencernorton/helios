"""Unit tests for loopback Range-streaming media server and media browser targets."""

from __future__ import annotations

import urllib.error
import urllib.request
from pathlib import Path

import pytest

from helios.backend import browser_target, local_media_server


@pytest.fixture(autouse=True)
def _cleanup_media_server():
    yield
    local_media_server.shutdown()


def test_range_streaming_and_player_wrapper(tmp_path: Path):
    sample = tmp_path / "demo clip.mp4"
    payload = bytes(range(256)) * 64  # 16 KiB deterministic payload
    sample.write_bytes(payload)

    player_url = local_media_server.register_media(sample)
    stream_url = local_media_server.register_media(sample, raw=True)

    assert player_url.startswith("http://127.0.0.1:")
    assert "/player/" in player_url
    assert "/media/" in stream_url
    assert local_media_server.original_path(player_url) == str(sample.resolve())
    assert local_media_server.original_uri(player_url) == sample.resolve().as_uri()

    # Player HTML page
    with urllib.request.urlopen(player_url) as resp:
        assert resp.status == 200
        assert "text/html" in resp.headers.get("Content-Type", "")
        assert "media-src 'self'" in resp.headers.get("Content-Security-Policy", "")
        html_body = resp.read().decode("utf-8")
        assert "<video" in html_body
        assert "demo clip.mp4" in html_body

    # Full stream GET
    with urllib.request.urlopen(stream_url) as resp:
        assert resp.status == 200
        assert resp.headers.get("Content-Type") == "video/mp4"
        assert resp.headers.get("Accept-Ranges") == "bytes"
        assert resp.read() == payload

    # HEAD request
    req = urllib.request.Request(stream_url, method="HEAD")
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        assert int(resp.headers.get("Content-Length", "0")) == len(payload)
        assert resp.read() == b""

    # Byte range 206 Partial Content
    req = urllib.request.Request(stream_url, headers={"Range": "bytes=100-199"})
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 206
        assert resp.headers.get("Content-Range") == f"bytes 100-199/{len(payload)}"
        assert resp.read() == payload[100:200]

    # Open-ended range
    req = urllib.request.Request(stream_url, headers={"Range": f"bytes={len(payload) - 16}-"})
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 206
        assert resp.read() == payload[-16:]

    # Suffix range
    req = urllib.request.Request(stream_url, headers={"Range": "bytes=-32"})
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 206
        assert resp.read() == payload[-32:]

    # Unsatisfiable range -> 416
    req = urllib.request.Request(stream_url, headers={"Range": f"bytes={len(payload) + 10}-"})
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req)
    assert exc.value.code == 416

    # Unknown token -> 404
    bad_url = stream_url.rsplit("/media/", 1)[0] + "/media/not-a-real-token/demo.mp4"
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(bad_url)
    assert exc.value.code == 404


def test_browser_target_media_routes_and_preserves_consent(tmp_path: Path):
    proj = tmp_path / "project"
    proj.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    in_video = proj / "inside.mp4"
    out_video = outside / "outside.mp4"
    in_video.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    out_video.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    in_url = browser_target.preview_url(str(in_video), str(proj))
    out_url = browser_target.preview_url(str(out_video), str(proj))

    assert in_url.startswith("http://127.0.0.1:")
    assert out_url.startswith("http://127.0.0.1:")
    assert browser_target.delocalize(in_url) == in_video.resolve().as_uri()
    assert browser_target.delocalize(out_url) == out_video.resolve().as_uri()

    # External open must work for video files now
    assert browser_target.external_uri(in_url) == in_video.resolve().as_uri()
    assert browser_target.external_uri(out_url) == out_video.resolve().as_uri()

    # Consent boundary must still protect files outside cwd
    assert browser_target.consent_scope(in_url, str(proj)) == ""
    assert browser_target.consent_scope(out_url, str(proj)) == str(out_video.resolve())

    # Local path resolution unwraps loopback media URLs
    assert browser_target.resolve_local_file_or_dir(out_url, str(proj)) == (str(out_video.resolve()), False)
