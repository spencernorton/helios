"""Client for an optional shared scratchpad — a shared context store for agent
sessions on several machines (handoffs, repo analyses, investigations).

The scratchpad is one HTTP service. Helios only writes to it, and only for the
"hand off this session" action (`write_entry`), which publishes a session's
resume coordinates the same way the MCP `scratch_handoff` tool does.

Transport: plain HTTP, optional X-API-Key header. stdlib urllib so Helios gains no new
dependency. Every call here is blocking network I/O — callers must run them
off the main loop.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from helios.backend.urlcheck import safe_http_url

# The endpoint comes from HELIOS_SCRATCHPAD_URL; the built-in default is a
# local listener, so a build with no configuration talks to nothing off-host.
# A bad override (non-http scheme, schemeless) is clamped back to the default
# rather than fed to urlopen.
BASE_URL = safe_http_url(
    os.environ.get("HELIOS_SCRATCHPAD_URL"), "http://127.0.0.1:9101"
)
API_KEY = os.environ.get("HELIOS_SCRATCHPAD_KEY", "")
TIMEOUT = 10


class ScratchpadError(Exception):
    """Raised for any transport / HTTP failure. Message is user-presentable."""


def _post(path: str, payload: dict) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{BASE_URL}{path}", data=body, method="POST"
    )
    req.add_header("Content-Type", "application/json")
    if API_KEY:
        req.add_header("X-API-Key", API_KEY)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        raise ScratchpadError(f"scratchpad HTTP {e.code} on {path}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ScratchpadError("can't reach the scratchpad") from e
    except json.JSONDecodeError as e:
        raise ScratchpadError("scratchpad returned malformed JSON") from e


def write_entry(
    key: str,
    data: object,
    *,
    summary: str = "",
    tags: list[str] | tuple[str, ...] = (),
    ttl_hours: float = 48.0,
    created_by: str = "helios",
) -> None:
    """Create or overwrite one entry (POST /scratch/write).

    Tag `handoff` is what session_context surfaces to other sessions — the
    caller sets it explicitly (the HTTP API, unlike the MCP scratch_handoff
    shim, adds no tags of its own)."""
    _post(
        "/scratch/write",
        {
            "key": key,
            "data": data,
            "summary": summary,
            "tags": list(tags),
            "ttl_hours": ttl_hours,
            "created_by": created_by,
        },
    )
