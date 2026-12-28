"""Python's garbage collector on the window's thread, as GTK and WebKit need it."""

from __future__ import annotations

import gc

_sweeps = 0


def collect_on_this_thread() -> None:
    """Free unreachable widgets only on the thread that runs the window.

    Python collects on whichever thread happens to allocate. WebKit ends the whole
    process if one of its views is freed on any other thread than the window's.
    """
    from gi.repository import GLib

    gc.disable()
    GLib.timeout_add_seconds(1, collect_garbage)


def collect_garbage() -> bool:
    """What Python would do by itself: often the young objects, seldom all of them."""
    global _sweeps
    if gc.get_count()[0] >= gc.get_threshold()[0]:
        _sweeps += 1
        gc.collect(0 if _sweeps % 60 else 2)  # 1 may only prepare in Python 3.14.0 to 3.14.4
    return True
