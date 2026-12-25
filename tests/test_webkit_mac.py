"""In which order GTK gets the events of a Mac window that shows a web page."""

import sys

import pytest

if sys.platform != "darwin":
    pytest.skip("Only macOS has AppKit", allow_module_level=True)
pytest.importorskip("gi")
from AppKit import NSApplication, NSEvent, NSEventMaskAny  # noqa: E402
from Foundation import NSDate, NSDefaultRunLoopMode  # noqa: E402

from helios import webkit_mac  # noqa: E402

DOWN, UP, MOVED = 1, 2, 5


def test_gtk_hears_of_the_movement_before_the_click(monkeypatch):
    """macOS 26 puts the click first if it closed the bubble that corrects a word."""
    app = NSApplication.sharedApplication()
    monkeypatch.setattr(webkit_mac, "_shown", {"a page"})
    make = NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_  # noqa: E501
    for kind, time in ((DOWN, 3), (MOVED, 1), (MOVED, 2), (UP, 4), (MOVED, 5)):
        app.postEvent_atStart_(make(kind, (0, 0), 0, time, 0, None, 0, 1, 1), False)
    taken, end = [], NSDate.dateWithTimeIntervalSinceNow_(5)
    while len(taken) < 4 and (event := app.nextEventMatchingMask_untilDate_inMode_dequeue_(
            NSEventMaskAny, end, NSDefaultRunLoopMode, True)):
        if event.timestamp() < 6:  # the others are real
            taken.append((event.type(), event.timestamp()))
    assert taken == [(MOVED, 2), (DOWN, 3), (UP, 4), (MOVED, 5)]
