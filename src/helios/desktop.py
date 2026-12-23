"""How each desktop differs. Everything not named here is the same on all of them.

GTK-free, so the backend may use it.
"""

from __future__ import annotations

import sys

MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"

#: Ubuntu's icon theme draws this name as a globe. Elsewhere Helios brings its own.
GLOBE_ICON = "globe-symbolic" if MAC or WINDOWS else "network-workgroup-symbolic"

_MAC_KEYS = {"Ctrl": "⌘", "Shift": "⇧", "Enter": "↩"}


def keys(shortcut: str) -> str:
    """A shortcut as this desktop writes it: "Ctrl+Shift+P" is "⇧⌘P" on a Mac."""
    if not MAC:
        return shortcut
    *held, key = shortcut.split("+")
    return "".join(_MAC_KEYS[name] for name in reversed(held)) + _MAC_KEYS.get(key, key)


def accel(accelerator: str) -> str:
    """GTK reads <Primary> as Control everywhere, but a Mac uses Command."""
    return accelerator.replace("<Primary>", "<Meta>") if MAC else accelerator
