"""Whether a newer Helios is out. Only the packaged Mac and Windows apps ask GitHub.

APT and the Snap Store bring new versions to Linux, and a run from source has Git.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request

from helios import __version__, desktop
from helios.backend.ui_state import store
from helios.log import get_logger

_log = get_logger("updates")

LATEST = "https://api.github.com/repos/spencernorton/helios/releases/latest"
DOWNLOADS = "https://github.com/spencernorton/helios/releases/latest"

ENABLED_KEY = "say_new_version"
CHECKED_KEY = "new_version_checked"  # when GitHub was last asked, in seconds since 1970
_DAY = 24 * 3600


def offered() -> bool:
    """Whether this copy of Helios has to look for new versions itself."""
    return (desktop.MAC or desktop.WINDOWS) and hasattr(sys, "_MEIPASS")


def enabled() -> bool:
    return bool(store().get(ENABLED_KEY, True))


def due() -> bool:
    return offered() and enabled() and not 0 <= time.time() - store().get(CHECKED_KEY, 0) < _DAY


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(number) for number in version.removeprefix("v").split("."))


def newer_version() -> str | None:
    """Ask GitHub. Waits for the network, so never call it on the main thread."""
    store().set(CHECKED_KEY, time.time())  # an attempt that fails counts too
    try:
        # Without a name of its own, urllib would tell GitHub the version of Python.
        request = urllib.request.Request(LATEST, headers={"User-Agent": "Helios"})
        with urllib.request.urlopen(request, timeout=10) as response:
            latest = _numbers(json.loads(response.read(1_000_000))["tag_name"])
        if latest > _numbers(__version__):
            return ".".join(map(str, latest))
    except Exception as error:  # noqa: BLE001  no network, a limit, an unknown answer: try another day
        _log.info("could not look for a new version: %s", error)
    return None
