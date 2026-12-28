import gc
import threading
import time

import pytest

from helios import gtk_runtime as runtime


def test_garbage_is_collected_on_the_window_thread_only():
    GLib = pytest.importorskip("gi.repository.GLib")
    freed_on = []

    class Widget:
        def __init__(self):
            self.me = self  # only the garbage collector can free it

        def __del__(self):
            freed_on.append(threading.get_ident())

    def allocate():
        for _ in range(20):
            Widget()
            kept = [[] for _ in range(5000)]
            for item in kept:
                item.append(item)

    runtime.collect_on_this_thread()
    assert not gc.isenabled()
    worker = threading.Thread(target=allocate)
    worker.start()
    worker.join()
    assert not freed_on
    end = time.monotonic() + 10
    while len(freed_on) < 20 and time.monotonic() < end:
        GLib.MainContext.default().iteration(False) or time.sleep(0.01)
    assert freed_on == [threading.get_ident()] * 20
