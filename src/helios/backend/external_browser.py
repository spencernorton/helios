"""Fast pure-Python CDP bridge for driving external web browsers (GTK-free).

Connects directly over localhost Chrome DevTools Protocol (HTTP + RFC 6455
WebSocket using only Python stdlib) to Brave, Chrome, Chromium, or Edge with
sub-20ms per-action latency and zero Node.js cold-start overhead. Reuses the
exact same ``browser_scripts`` phantom cursor, ``@e`` snapshot refs, and
Shadow DOM/iframe piercing as Helios's built-in browser pane.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import secrets
import shutil
import socket
import struct
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from helios import paths
from helios.backend import browser_scripts, ui_state
from helios.backend.process.env_scrub import scrubbed_child_env
from helios.log import get_logger

_log = get_logger("external_browser")

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_CANDIDATE_BINARIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("brave", "Brave", ("brave-browser", "brave-browser-stable", "brave")),
    ("chrome", "Chrome", ("google-chrome", "google-chrome-stable")),
    ("chromium", "Chromium", ("chromium", "chromium-browser")),
    ("edge", "Edge", ("microsoft-edge", "microsoft-edge-stable")),
    ("firefox", "Firefox", ("firefox",)),
)
_DEVTOOLS_PORT_FILES: tuple[tuple[str, Path], ...] = (
    ("Brave", Path.home() / ".config" / "BraveSoftware" / "Brave-Browser" / "DevToolsActivePort"),
    ("Chrome", Path.home() / ".config" / "google-chrome" / "DevToolsActivePort"),
    ("Chromium", Path.home() / ".config" / "chromium" / "DevToolsActivePort"),
    ("Edge", Path.home() / ".config" / "microsoft-edge" / "DevToolsActivePort"),
)
_COMMON_CDP_PORTS: tuple[int, ...] = (9222, 9223, 9224)

_LOCK = threading.Lock()
_MANAGED_PROC: subprocess.Popen | None = None
_MANAGED_PORT: int = 0
_MANAGED_NAME: str = ""


@dataclass(frozen=True)
class InstalledBrowser:
    key: str
    label: str
    binary: str
    supports_cdp: bool


@dataclass(frozen=True)
class CdpEndpoint:
    port: int
    browser: str
    source: str
    websocket_url: str = ""


def discover_installed() -> list[InstalledBrowser]:
    found: list[InstalledBrowser] = []
    for key, label, candidates in _CANDIDATE_BINARIES:
        for cmd in candidates:
            path = shutil.which(cmd)
            if path:
                found.append(InstalledBrowser(key, label, path, supports_cdp=(key != "firefox")))
                break
    return found


def _http_json(port: int, path: str, *, method: str = "GET", timeout: float = 1.2) -> Any:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        body = resp.read(2 * 1024 * 1024)
        if resp.status >= 400:
            raise RuntimeError(f"CDP HTTP {resp.status} on {path}")
        if not body:
            return None
        try:
            return json.loads(body.decode("utf-8", errors="replace"))
        except ValueError:
            return body.decode("utf-8", errors="replace")
    finally:
        conn.close()


def _probe_cdp_port(port: int, source: str, timeout: float = 0.25) -> CdpEndpoint | None:
    if not (1 <= port <= 65535):
        return None
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            pass
    except OSError:
        return None
    try:
        info = _http_json(port, "/json/version", timeout=max(0.5, timeout))
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    browser = str(info.get("Browser") or "Chromium")
    ws = str(info.get("webSocketDebuggerUrl") or "")
    return CdpEndpoint(port=port, browser=browser, source=source, websocket_url=ws)


def discover_cdp_endpoints() -> list[CdpEndpoint]:
    seen_ports: set[int] = set()
    endpoints: list[CdpEndpoint] = []

    with _LOCK:
        managed_port = _MANAGED_PORT
        managed_proc = _MANAGED_PROC
        managed_name = _MANAGED_NAME
    if managed_port and managed_proc is not None and managed_proc.poll() is None:
        ep = _probe_cdp_port(managed_port, f"Helios managed {managed_name or 'browser'}")
        if ep is not None:
            endpoints.append(ep)
            seen_ports.add(managed_port)

    env_port = os.environ.get("HELIOS_CDP_PORT", "").strip()
    if env_port.isdigit():
        p = int(env_port)
        if p not in seen_ports:
            ep = _probe_cdp_port(p, "HELIOS_CDP_PORT")
            if ep is not None:
                endpoints.append(ep)
                seen_ports.add(p)

    for label, port_file in _DEVTOOLS_PORT_FILES:
        if not port_file.is_file():
            continue
        try:
            first = port_file.read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
            p = int(first)
        except (OSError, IndexError, ValueError):
            continue
        if p not in seen_ports:
            ep = _probe_cdp_port(p, f"{label} DevToolsActivePort")
            if ep is not None:
                endpoints.append(ep)
                seen_ports.add(p)

    for p in _COMMON_CDP_PORTS:
        if p in seen_ports:
            continue
        ep = _probe_cdp_port(p, f"localhost:{p}")
        if ep is not None:
            endpoints.append(ep)
            seen_ports.add(p)

    return endpoints


def discover_summary() -> str:
    installed = discover_installed()
    endpoints = discover_cdp_endpoints()
    parts: list[str] = []
    if endpoints:
        active = ", ".join(f"{ep.browser.split('/')[0]} (:{ep.port})" for ep in endpoints[:3])
        parts.append(f"CDP active: {active}")
    if installed:
        parts.append("Installed: " + ", ".join(b.label for b in installed))
    if not parts:
        return "No supported external web browser found on PATH."
    if not endpoints:
        parts.append("CDP auto-launches on demand or attaches on :9222")
    return " · ".join(parts)


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def launch_managed_browser(
    preferred: str = "",
    *,
    headless: bool = False,
) -> CdpEndpoint:
    """Start a fast, dedicated CDP-enabled Brave/Chrome/Chromium profile."""
    global _MANAGED_PROC, _MANAGED_PORT, _MANAGED_NAME
    installed = [b for b in discover_installed() if b.supports_cdp]
    if not installed:
        raise RuntimeError("No Chromium-based browser (Brave, Chrome, Chromium, Edge) is installed.")
    chosen = installed[0]
    if preferred:
        needle = preferred.strip().lower()
        for b in installed:
            if needle in b.key or needle in b.label.lower():
                chosen = b
                break

    with _LOCK:
        if _MANAGED_PROC is not None and _MANAGED_PROC.poll() is None and _MANAGED_PORT:
            ep = _probe_cdp_port(_MANAGED_PORT, f"Helios managed {_MANAGED_NAME}")
            if ep is not None:
                return ep
        port = _pick_free_port()
        profile_dir = paths.state_dir() / "external-browser-profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            chosen.binary,
            f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
        ]
        if headless:
            cmd.append("--headless=new")
        cmd.append("about:blank")
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=scrubbed_child_env(desktop=True),
        )
        _MANAGED_PROC = proc
        _MANAGED_PORT = port
        _MANAGED_NAME = chosen.label

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{chosen.label} exited early (code {proc.returncode}).")
        ep = _probe_cdp_port(port, f"Helios managed {chosen.label}", timeout=0.25)
        if ep is not None:
            return ep
        time.sleep(0.12)
    raise RuntimeError(f"Timed out waiting for {chosen.label} CDP endpoint on port {port}.")


def shutdown_managed_browser() -> None:
    global _MANAGED_PROC, _MANAGED_PORT, _MANAGED_NAME
    with _LOCK:
        proc = _MANAGED_PROC
        _MANAGED_PROC = None
        _MANAGED_PORT = 0
        _MANAGED_NAME = ""
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


# ── Minimal RFC 6455 localhost WebSocket client for CDP ───────────────────


class _LocalCdpSocket:
    """Tiny synchronous RFC 6455 WebSocket client for localhost CDP targets."""

    def __init__(self, ws_url: str, *, timeout: float = 12.0) -> None:
        parts = urlsplit(ws_url)
        host = parts.hostname or "127.0.0.1"
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("Refusing non-loopback CDP WebSocket host.")
        port = parts.port or 80
        resource = parts.path or "/"
        if parts.query:
            resource += "?" + parts.query
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._buf = bytearray()
        self._seq = 0
        self._handshake(host, port, resource)

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def __enter__(self) -> _LocalCdpSocket:
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def _handshake(self, host: str, port: int, resource: str) -> None:
        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        req = (
            f"GET {resource} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        self._sock.sendall(req)
        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket closed during handshake.")
            self._buf.extend(chunk)
        sep = self._buf.index(b"\r\n\r\n")
        header = bytes(self._buf[:sep]).decode("latin-1")
        del self._buf[: sep + 4]
        if "101" not in header.splitlines()[0]:
            raise RuntimeError(f"CDP WebSocket upgrade failed: {header.splitlines()[0]}")
        expected = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        if expected not in header:
            raise RuntimeError("CDP WebSocket accept key mismatch.")

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise RuntimeError("CDP WebSocket closed unexpectedly.")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, payload: bytes, *, opcode: int = 0x1) -> None:
        mask = secrets.token_bytes(4)
        length = len(payload)
        head = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            head.append(0x80 | length)
        elif length < 65536:
            head.append(0x80 | 126)
            head.extend(struct.pack("!H", length))
        else:
            head.append(0x80 | 127)
            head.extend(struct.pack("!Q", length))
        head.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(head) + masked)

    def _recv_message(self) -> str:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            data = self._recv_exact(length)
            if masked:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if opcode == 0x8:  # close
                raise RuntimeError("CDP WebSocket closed by browser.")
            if opcode == 0x9:  # ping -> pong
                self._send_frame(data, opcode=0xA)
                continue
            if opcode == 0xA:  # pong
                continue
            fragments.append(data)
            if fin:
                return b"".join(fragments).decode("utf-8", errors="replace")

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._seq += 1
        req_id = self._seq
        msg = json.dumps({"id": req_id, "method": method, "params": params or {}}, separators=(",", ":"))
        self._send_frame(msg.encode("utf-8"))
        while True:
            raw = self._recv_message()
            packet = json.loads(raw)
            if packet.get("id") != req_id:
                continue
            if "error" in packet:
                err = packet["error"]
                raise RuntimeError(str(err.get("message") if isinstance(err, dict) else err))
            return packet.get("result") if isinstance(packet.get("result"), dict) else {}


# ── High-level External Browser Tool Dispatcher ──────────────────────────


def _active_endpoint(*, launch_if_needed: bool = False, preferred: str = "", headless: bool = False) -> CdpEndpoint:
    endpoints = discover_cdp_endpoints()
    if endpoints:
        return endpoints[0]
    if launch_if_needed:
        return launch_managed_browser(preferred, headless=headless)
    raise RuntimeError(
        "No external browser CDP endpoint found. Call external_browser_open "
        "(which auto-launches a fast CDP browser) or start Brave/Chrome with "
        "--remote-debugging-port=9222."
    )


def _list_tabs(port: int) -> list[dict[str, Any]]:
    raw = _http_json(port, "/json/list")
    if not isinstance(raw, list):
        return []
    tabs: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict) or item.get("type") != "page":
            continue
        tabs.append({
            "tab": str(item.get("id") or ""),
            "title": str(item.get("title") or ""),
            "url": str(item.get("url") or ""),
            "ws_url": str(item.get("webSocketDebuggerUrl") or ""),
        })
    return tabs


def _select_tab(port: int, tab_id: str = "") -> dict[str, Any]:
    tabs = _list_tabs(port)
    if not tabs:
        raise RuntimeError("No open page tabs in the connected external browser.")
    if tab_id:
        for t in tabs:
            if t["tab"] == tab_id:
                return t
        raise RuntimeError(f"No external browser tab with id {tab_id!r}.")
    return tabs[0]


def _eval_json(ws_url: str, expression: str) -> dict[str, Any]:
    with _LocalCdpSocket(ws_url) as cdp:
        res = cdp.call("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
        })
    if "exceptionDetails" in res:
        return {"ok": False, "error": str(res["exceptionDetails"].get("text") or "JS error")}
    val = (res.get("result") or {}).get("value")
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {"ok": True, "value": val}


def _phantom_enabled() -> bool:
    return bool(ui_state.store().get(ui_state.BROWSER_PHANTOM_CURSOR_KEY, True))


def handle_tool(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Execute one ``external_browser_*`` tool synchronously (run off GTK main thread)."""
    try:
        if tool == "external_browser_status":
            installed = [
                {"key": b.key, "label": b.label, "binary": b.binary, "supports_cdp": b.supports_cdp}
                for b in discover_installed()
            ]
            eps = discover_cdp_endpoints()
            tabs = _list_tabs(eps[0].port) if eps else []
            return {
                "ok": True,
                "summary": discover_summary(),
                "installed": installed,
                "endpoints": [{"port": e.port, "browser": e.browser, "source": e.source} for e in eps],
                "tabs": [{"tab": t["tab"], "title": t["title"], "url": t["url"]} for t in tabs],
            }

        if tool == "external_browser_open":
            url = str(args.get("url") or "").strip()
            if not url:
                return {"ok": False, "error": 'external_browser_open needs "url".'}
            if "://" not in url:
                url = ("http://" if url.startswith(("localhost", "127.")) else "https://") + url
            ep = _active_endpoint(
                launch_if_needed=args.get("launch_if_needed", True) is not False,
                preferred=str(args.get("browser") or ""),
                headless=bool(args.get("headless")),
            )
            new_tab = args.get("new_tab", True) is not False
            if new_tab:
                try:
                    created = _http_json(ep.port, f"/json/new?{quote(url, safe=':/?&=#%')}", method="PUT")
                except Exception:
                    created = _http_json(ep.port, f"/json/new?{quote(url, safe=':/?&=#%')}", method="GET")
                tab_id = str(created.get("id") or "") if isinstance(created, dict) else ""
                ws_url = str(created.get("webSocketDebuggerUrl") or "") if isinstance(created, dict) else ""
            else:
                tab = _select_tab(ep.port)
                tab_id, ws_url = tab["tab"], tab["ws_url"]
                with _LocalCdpSocket(ws_url) as cdp:
                    cdp.call("Page.enable")
                    cdp.call("Page.navigate", {"url": url})
            # Brief load settle (up to 4s polling readyState).
            if ws_url:
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline:
                    try:
                        st = _eval_json(ws_url, "JSON.stringify({ready: document.readyState, title: document.title, url: location.href})")
                        if st.get("ready") in ("interactive", "complete") and st.get("url") != "about:blank":
                            return {"ok": True, "tab": tab_id, "title": st.get("title") or "", "url": st.get("url") or url, "port": ep.port, "browser": ep.browser}
                    except Exception:
                        pass
                    time.sleep(0.1)
            return {"ok": True, "tab": tab_id, "url": url, "port": ep.port, "browser": ep.browser}

        ep = _active_endpoint(launch_if_needed=False)
        tab = _select_tab(ep.port, str(args.get("tab") or ""))
        ws_url = tab["ws_url"]
        if not ws_url:
            return {"ok": False, "error": "Selected tab does not expose a CDP WebSocket URL."}

        if tool == "external_browser_snapshot":
            max_el = args.get("max_elements")
            max_el = max_el if isinstance(max_el, int) and 1 <= max_el <= 300 else 120
            script = browser_scripts.snapshot_script(
                max_elements=max_el,
                include_text=bool(args.get("include_text")),
                annotate=bool(args.get("annotate")),
            )
            res = _eval_json(ws_url, script)
            res.setdefault("tab", tab["tab"])
            return res

        if tool == "external_browser_click":
            x, y = args.get("x"), args.get("y")
            has_xy = isinstance(x, (int, float)) and isinstance(y, (int, float))
            script = browser_scripts.click_script(
                ref=str(args.get("ref") or ""),
                selector=str(args.get("selector") or ""),
                text=str(args.get("text") or ""),
                x=float(x) if has_xy else None,
                y=float(y) if has_xy else None,
                button=str(args.get("button") or "left"),
                double_click=bool(args.get("double_click")),
                phantom=_phantom_enabled(),
            )
            res = _eval_json(ws_url, script)
            res.setdefault("tab", tab["tab"])
            return res

        if tool == "external_browser_type":
            if not isinstance(args.get("text"), str):
                return {"ok": False, "error": 'external_browser_type needs "text".'}
            script = browser_scripts.type_script(
                ref=str(args.get("ref") or ""),
                selector=str(args.get("selector") or ""),
                text=args["text"],
                clear=args.get("clear", True) is not False,
                submit=bool(args.get("submit")),
                phantom=_phantom_enabled(),
            )
            res = _eval_json(ws_url, script)
            res.setdefault("tab", tab["tab"])
            return res

        if tool == "external_browser_screenshot":
            annotate = bool(args.get("annotate"))
            if annotate:
                _eval_json(ws_url, browser_scripts.snapshot_script(max_elements=80, annotate=True))
                time.sleep(0.06)
            try:
                with _LocalCdpSocket(ws_url) as cdp:
                    params: dict[str, Any] = {"format": "png"}
                    if args.get("full_page"):
                        params["captureBeyondViewport"] = True
                    shot = cdp.call("Page.captureScreenshot", params)
            finally:
                if annotate:
                    try:
                        _eval_json(ws_url, browser_scripts.clear_marks_script())
                    except Exception:
                        pass
            b64 = str(shot.get("data") or "")
            if not b64:
                return {"ok": False, "error": "External browser returned an empty screenshot."}
            return {"ok": True, "tab": tab["tab"], "title": tab["title"], "url": tab["url"], "png_base64": b64}

        if tool == "external_browser_close_tab":
            _http_json(ep.port, f"/json/close/{tab['tab']}")
            return {"ok": True, "closed": tab["tab"]}

        return {"ok": False, "error": f"Unknown external browser tool: {tool}"}
    except Exception as exc:
        _log.debug("external browser tool %s failed: %s", tool, exc)
        return {"ok": False, "error": str(exc)}
