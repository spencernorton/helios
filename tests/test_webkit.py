"""The half of a web view that macOS and Windows share (webkit.py), without an engine."""

from __future__ import annotations

import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from helios.webkit import FileRequest, NativeWebView, WebContext  # noqa: E402


class _View(NativeWebView):
    """A page that hangs: it never sends a picture."""

    __gtype_name__ = "HeliosTestWebView"
    on_top = False

    def _place(self, *_where) -> None:
        self.on_top = True

    def _hide(self) -> None:
        self.on_top = False

    def _take_keys(self, _on) -> None: ...

    def get_snapshot(self, *_args) -> None: ...


def _run(ready=lambda: False, seconds=5.0) -> bool:
    end = time.monotonic() + seconds
    while not ready() and time.monotonic() < end:
        GLib.MainContext.default().iteration(False)
        time.sleep(0.005)
    return ready()


def test_a_page_never_lies_over_a_dialog():
    if not Gtk.init_check():
        pytest.skip("GTK display is unavailable")
    view, dialog = _View(), Adw.Dialog(child=Gtk.Label(label="Settings"))
    window = Adw.ApplicationWindow(content=view)
    window.present()
    assert _run(lambda: view.on_top)
    dialog.present(window)
    assert _run(lambda: not view.on_top)

    view.set_visible(False)
    view.set_visible(True)  # as another tab that finishes while the dialog is open
    assert not _run(lambda: view.on_top, 0.5)

    view.set_visible(False)
    dialog.force_close()
    view.set_visible(True)
    assert _run(lambda: view.on_top)
    window.destroy()


def test_every_request_of_a_page_gets_an_answer():
    context, answers = WebContext.new(), []

    def broken(request) -> None:
        assert request.get_path() == "/100%.png"  # not a correct address, but pages have such
        raise RuntimeError("the disk is gone")

    context.register_uri_scheme("helios-file", broken)
    context.schemes["helios-file"](FileRequest(None, "helios-file://key/100%.png?1", lambda *it: answers.append(it)))
    assert [error.message for _data, _mime, error in answers] == ["the disk is gone"]
