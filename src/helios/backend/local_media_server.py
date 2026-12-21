"""Loopback HTTP Range-streaming server for local audio and video previews.

WebKitGTK runs its ``WebKitWebProcess`` (and embedded GStreamer pipeline) inside
a bubblewrap sandbox that cannot open arbitrary ``file://`` paths on disk, and
GStreamer does not understand custom WebKit URI schemes like ``helios-file://``.
Serving explicitly registered local media files over ``127.0.0.1`` with random
per-file tokens and HTTP ``206 Partial Content`` byte-range support lets
WebKitGTK play and scrub large local videos smoothly without weakening its
sandbox or loading multi-hundred-megabyte files into memory.
"""

from __future__ import annotations

import html
import mimetypes
import os
import re
import secrets
import stat
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

_CHUNK_BYTES = 256 * 1024
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

_EXTRA_MIME: dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".ogv": "video/ogg",
    ".avi": "video/x-msvideo",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
}

_AUDIO_EXTS = frozenset({".mp3", ".wav", ".ogg", ".opus", ".flac", ".m4a"})


def guess_media_mime(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext in _EXTRA_MIME:
        return _EXTRA_MIME[ext]
    guess = mimetypes.guess_type(path)[0] or ""
    if guess.startswith(("video/", "audio/")):
        return guess
    return "application/octet-stream"


def _parse_range(header: str, total_size: int) -> tuple[int, int] | None:
    """Parse a single HTTP ``Range: bytes=...`` header.

    Returns ``(start, end)`` inclusive, or ``None`` when unsatisfiable/invalid.
    """
    if total_size <= 0:
        return None
    raw = (header or "").strip()
    if "," in raw:
        raw = raw.split(",", 1)[0].strip()
    m = _RANGE_RE.match(raw)
    if not m:
        return None
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        return None
    if not start_s:
        # Suffix range: last N bytes.
        suffix = int(end_s)
        if suffix <= 0:
            return None
        start = max(0, total_size - suffix)
        return start, total_size - 1
    start = int(start_s)
    if start >= total_size:
        return None
    end = int(end_s) if end_s else (total_size - 1)
    if end < start:
        return None
    return start, min(end, total_size - 1)


def _player_html(stream_path: str, filename: str, mime: str, *, is_audio: bool) -> bytes:
    safe_name = html.escape(filename)
    safe_src = html.escape(stream_path, quote=True)
    safe_mime = html.escape(mime, quote=True)
    if is_audio:
        media_tag = (
            f'<audio id="m" controls autoplay preload="metadata" '
            f'src="{safe_src}" type="{safe_mime}"></audio>'
        )
    else:
        media_tag = (
            f'<video id="m" controls autoplay playsinline preload="metadata" '
            f'src="{safe_src}" type="{safe_mime}"></video>'
        )
    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; media-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>{safe_name}</title>
<style>
:root {{ color-scheme: dark; }}
* {{ box-sizing: border-box; }}
html, body {{
  margin: 0; padding: 0; width: 100%; height: 100%;
  background: #101216; color: #e8ecf2;
  font: 13px/1.4 system-ui, -apple-system, Cantarell, "Ubuntu Sans", sans-serif;
  display: flex; flex-direction: column; overflow: hidden;
}}
header {{
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 8px 14px; background: #171a20; border-bottom: 1px solid rgba(255,255,255,0.08);
}}
.name {{ font-weight: 600; flex: 1; min-width: 140px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.speeds {{ display: flex; gap: 4px; }}
button {{
  background: rgba(255,255,255,0.07); color: #e8ecf2;
  border: 1px solid rgba(255,255,255,0.12); border-radius: 6px;
  padding: 3px 8px; font: inherit; cursor: pointer;
}}
button:hover {{ background: rgba(255,255,255,0.14); }}
button.active {{ background: rgba(255,255,255,0.22); border-color: rgba(255,255,255,0.42); color: #fff; font-weight: 600; }}
main {{
  flex: 1; min-height: 0; display: flex; align-items: center; justify-content: center;
  padding: 10px;
}}
video {{ max-width: 100%; max-height: 100%; border-radius: 6px; background: #000; outline: none; }}
audio {{ width: min(560px, 92%); }}
.hint {{ color: rgba(232,236,242,0.55); font-size: 12px; }}
#err {{
  display: none; padding: 10px 14px; background: rgba(224,27,36,0.18);
  border-top: 1px solid rgba(224,27,36,0.45); color: #ffd4d6;
}}
</style>
</head>
<body>
<header>
  <span class="name" title="{safe_name}">{safe_name}</span>
  <span class="hint">Space play · ←/→ ±5s · ,/. frame · F fullscreen</span>
  <div class="speeds" role="group" aria-label="Playback speed">
    <button data-rate="0.5">0.5×</button>
    <button data-rate="1" class="active">1×</button>
    <button data-rate="1.5">1.5×</button>
    <button data-rate="2">2×</button>
  </div>
</header>
<main>{media_tag}</main>
<div id="err"></div>
<script>
const m = document.getElementById("m");
const err = document.getElementById("err");
const btns = [...document.querySelectorAll("button[data-rate]")];
btns.forEach(b => b.addEventListener("click", () => {{
  m.playbackRate = parseFloat(b.dataset.rate);
  btns.forEach(x => x.classList.toggle("active", x === b));
}}));
m.addEventListener("error", () => {{
  const code = m.error ? m.error.code : 0;
  err.textContent = "Could not play media (error " + code + "). Try Open externally in the toolbar.";
  err.style.display = "block";
}});
document.addEventListener("keydown", e => {{
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.code === "Space") {{ e.preventDefault(); m.paused ? m.play() : m.pause(); }}
  else if (e.key === "ArrowLeft") {{ e.preventDefault(); m.currentTime = Math.max(0, m.currentTime - 5); }}
  else if (e.key === "ArrowRight") {{ e.preventDefault(); m.currentTime = Math.min(m.duration || 1e9, m.currentTime + 5); }}
  else if (e.key === ",") {{ e.preventDefault(); m.pause(); m.currentTime = Math.max(0, m.currentTime - 1/24); }}
  else if (e.key === ".") {{ e.preventDefault(); m.pause(); m.currentTime = Math.min(m.duration || 1e9, m.currentTime + 1/24); }}
  else if (e.key === "m" || e.key === "M") {{ m.muted = !m.muted; }}
  else if ((e.key === "f" || e.key === "F") && m.requestFullscreen) {{ m.requestFullscreen().catch(() => {{}}); }}
}});
</script>
</body>
</html>"""
    return doc.encode("utf-8")


class _LoopbackMediaServer:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int = 0
        self._token_to_path: dict[str, str] = {}
        self._path_to_token: dict[str, str] = {}

    def _ensure_started_locked(self) -> int:
        if self._server is not None:
            return self._port
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

            def do_HEAD(self) -> None:  # noqa: N802
                self._serve(head_only=True)

            def do_GET(self) -> None:  # noqa: N802
                self._serve(head_only=False)

            def _serve(self, *, head_only: bool) -> None:
                parts = [p for p in urlsplit(self.path).path.split("/") if p]
                if len(parts) < 2 or parts[0] not in {"player", "media"}:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                route, token = parts[0], parts[1]
                real_path = owner._lookup_token(token)
                if not real_path:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                if route == "player":
                    name = Path(real_path).name
                    mime = guess_media_mime(real_path)
                    stream_path = f"/media/{token}/{quote(name)}"
                    body = _player_html(
                        stream_path,
                        name,
                        mime,
                        is_audio=Path(real_path).suffix.lower() in _AUDIO_EXTS,
                    )
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header(
                        "Content-Security-Policy",
                        "default-src 'none'; media-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'",
                    )
                    self.end_headers()
                    if not head_only:
                        try:
                            self.wfile.write(body)
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            pass
                    return
                self._stream_file(real_path, head_only=head_only)

            def _stream_file(self, real_path: str, *, head_only: bool) -> None:
                fd = -1
                try:
                    fd = os.open(real_path, os.O_RDONLY | os.O_CLOEXEC)
                    st = os.fstat(fd)
                    if not stat.S_ISREG(st.st_mode):
                        self.send_error(HTTPStatus.FORBIDDEN)
                        return
                    total = st.st_size
                except OSError:
                    if fd >= 0:
                        os.close(fd)
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return

                mime = guess_media_mime(real_path)
                range_hdr = self.headers.get("Range")
                start, end = 0, max(0, total - 1)
                status = HTTPStatus.OK
                if range_hdr:
                    parsed = _parse_range(range_hdr, total)
                    if parsed is None:
                        os.close(fd)
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    start, end = parsed
                    status = HTTPStatus.PARTIAL_CONTENT

                length = (end - start + 1) if total > 0 else 0
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", mime)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    if status == HTTPStatus.PARTIAL_CONTENT:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.send_header("Content-Length", str(length))
                    self.end_headers()
                    if head_only or length == 0:
                        return
                    with os.fdopen(fd, "rb") as fh:
                        fd = -1
                        if start:
                            fh.seek(start)
                        remaining = length
                        while remaining > 0:
                            chunk = fh.read(min(_CHUNK_BYTES, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    if fd >= 0:
                        os.close(fd)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        self._server = server
        self._port = int(server.server_address[1])
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.25},
            name="helios-local-media",
            daemon=True,
        )
        thread.start()
        self._thread = thread
        return self._port

    def _lookup_token(self, token: str) -> str | None:
        with self._lock:
            return self._token_to_path.get(token)

    def register(self, path: str | Path, *, raw: bool = False) -> str:
        real = os.path.realpath(path)
        st = os.stat(real)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Not a regular file: {real}")
        with self._lock:
            port = self._ensure_started_locked()
            token = self._path_to_token.get(real)
            if token is None:
                token = secrets.token_urlsafe(18)
                self._path_to_token[real] = token
                self._token_to_path[token] = real
        route = "media" if raw else "player"
        return f"http://127.0.0.1:{port}/{route}/{token}/{quote(Path(real).name)}"

    def original_path(self, url: str) -> str | None:
        try:
            parts = urlsplit(url or "")
        except ValueError:
            return None
        if parts.scheme != "http" or parts.hostname != "127.0.0.1":
            return None
        with self._lock:
            if not self._port or parts.port != self._port:
                return None
            segs = [p for p in parts.path.split("/") if p]
            if len(segs) < 2 or segs[0] not in {"player", "media"}:
                return None
            return self._token_to_path.get(segs[1])

    def original_uri(self, url: str) -> str | None:
        real = self.original_path(url)
        return Path(real).as_uri() if real else None

    def shutdown(self) -> None:
        with self._lock:
            server = self._server
            thread = self._thread
            self._server = None
            self._thread = None
            self._port = 0
            self._token_to_path.clear()
            self._path_to_token.clear()
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)


_SERVER = _LoopbackMediaServer()


def register_media(path: str | Path, *, raw: bool = False) -> str:
    """Register a local audio/video file and return its loopback player URL."""
    return _SERVER.register(path, raw=raw)


def original_path(url: str) -> str | None:
    """Resolve a loopback media URL back to its original real filesystem path."""
    return _SERVER.original_path(url)


def original_uri(url: str) -> str | None:
    """Resolve a loopback media URL back to its original ``file://`` URI."""
    return _SERVER.original_uri(url)


def shutdown() -> None:
    """Stop the loopback media server and clear all registered tokens."""
    _SERVER.shutdown()
