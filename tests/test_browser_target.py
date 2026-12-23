"""What the browser pane will load, and what an agent may use without asking."""

from __future__ import annotations

import os

import pytest

from helios.backend.browser_target import (
    TargetError,
    consent_scope,
    delocalize,
    external_uri,
    free_roots,
    is_web_scope,
    localize,
    resolve,
)


def test_agent_and_url_bar_text_resolve_to_loadable_urls(tmp_path):
    report = tmp_path / "out" / "report.html"
    report.parent.mkdir()
    report.write_text("<h1>ok</h1>")
    assert resolve("out/report.html", str(tmp_path)) == report.resolve().as_uri()
    assert resolve(str(report)) == report.resolve().as_uri()
    assert resolve("localhost:5173/app") == "http://localhost:5173/app"
    assert resolve("127.0.0.1:8000") == "http://127.0.0.1:8000"
    assert resolve("0.0.0.0:8000") == "http://0.0.0.0:8000"
    assert resolve("example.com:8080/x") == "https://example.com:8080/x"
    assert resolve("docs.python.org/3/") == "https://docs.python.org/3/"
    assert resolve("https://example.com") == "https://example.com"
    assert resolve(report.as_uri()) == report.as_uri()
    assert resolve(report.as_uri().replace("file://", "file://localhost")) == report.as_uri()


@pytest.mark.parametrize("text", [
    "", "javascript:alert(1)", "data:text/html,<b>x</b>", "mailto:a@b.c",
    "file:relative.html", "file:///does-not-exist.html", "file://other-host/a.html",
    "missing.html", "no such thing", "https:///foo.html", "localhost:65536",
])
def test_everything_else_is_refused(tmp_path, text):
    with pytest.raises(TargetError):
        resolve(text, str(tmp_path))


def test_project_files_and_loopback_are_free_everything_else_asks(tmp_path):
    project = tmp_path / "proj"
    (project / "out").mkdir(parents=True)
    (project / "out" / "r.html").write_text("ok")
    cwd = str(project)

    # Project files are served through helios-file, which the agent may use...
    local = localize(resolve("out/r.html", cwd), cwd)
    assert local.startswith("helios-file://") and local.endswith("/out/r.html")
    assert consent_scope(local, cwd) == ""
    # ...but another chat's project is not this agent's to read.
    assert consent_scope(local, str(tmp_path / "elsewhere")) == str(project)
    for url in ("http://localhost:3000/", "http://127.0.0.1:8000", "http://[::1]:9000/", "http://0.0.0.0:8000"):
        assert consent_scope(url, cwd) == "", url
    assert consent_scope("https://mail.example.com/inbox", cwd) == "mail.example.com"
    assert consent_scope("http://localhost.evil.com/", cwd) == "localhost.evil.com"
    assert consent_scope("http://192.0.2.5:8000", cwd) == "192.0.2.5"
    # A file:// page can frame any file, so it is never free — even in the project.
    assert consent_scope((project / "out" / "r.html").as_uri(), cwd) == str(project / "out" / "r.html")
    # The real path: macOS keeps /etc and /tmp under /private.
    assert consent_scope("file:///etc/passwd", cwd) == os.path.realpath("/etc/passwd")
    assert localize("file:///etc/passwd", cwd) == "file:///etc/passwd"
    # A popup's about:blank inherits its opener's origin, so it is never free.
    assert consent_scope("about:blank", cwd) == "about:blank"
    assert is_web_scope("mail.example.com") and not is_web_scope("/etc/passwd")
    assert not is_web_scope("about:blank")
    # The temp directory is shared by every program: not free either.
    assert free_roots(str(project)) == [str(project.resolve())]
    assert consent_scope(localize("file:///tmp/x.html", ""), cwd) == os.path.realpath("/tmp/x.html")


def test_fragments_survive_and_project_urls_map_back_for_other_apps(tmp_path):
    project = tmp_path / "proj"  # tmp_path is HOME under conftest
    project.mkdir()
    (project / "r.html").write_text("ok")
    local = localize(resolve(f"file://{project}/r.html?x=1#kpi"), str(project))
    assert local.startswith("helios-file://") and local.endswith("/r.html?x=1#kpi")
    assert delocalize(local) == f"file://{project.resolve()}/r.html?x=1#kpi"
    assert resolve(local) == delocalize(local)
    with pytest.raises(TargetError):
        resolve("file://[::1/x")


def test_markdown_paths_preserve_literal_names_and_decode_link_destinations(tmp_path):
    report = tmp_path / "Mockup (dark) & 日本語.html"
    report.touch()
    literal = tmp_path / "another#mockup.html"
    literal.touch()
    path = report.as_uri()
    assert resolve(report.name, str(tmp_path)) == path
    assert resolve(path.split("/")[-1] + "#layout", str(tmp_path)) == f"{path}#layout"
    assert resolve(f"{report}#layout", str(tmp_path)) == f"{path}#layout"
    assert resolve(literal.name, str(tmp_path)) == literal.as_uri()
    with pytest.raises(TargetError, match="Choose a file"):
        resolve(tmp_path.as_uri())


def test_external_preview_accepts_documents_without_launching_arbitrary_files(tmp_path):
    report = (tmp_path / "report.html").as_uri()
    script = (tmp_path / "test.desktop").as_uri()
    assert external_uri(localize(report, str(tmp_path))) == report
    assert external_uri(script) is None
    assert external_uri("https://example.com/") == "https://example.com/"
    assert external_uri("about:blank") is None


def test_a_file_address_works_the_way_agents_write_it(tmp_path):
    page = tmp_path / "a page.html"
    page.write_text("x")
    assert resolve(f"file://{page}".replace(" ", "%20")) == resolve(str(page))


@pytest.mark.parametrize("path", ["//server/share/x.png", "\\\\server\\share\\x.png"])
def test_nothing_looks_at_a_file_on_another_computer(path, monkeypatch):
    from helios import desktop
    from helios.backend import attachments, browser_target
    from helios.backend.process import openrouter_tools

    def touched(*_args):
        raise AssertionError("Windows would sign in to that computer")

    monkeypatch.setattr(desktop, "WINDOWS", True)
    monkeypatch.setattr(browser_target, "_plain", lambda text: text.replace("\\", "/"))
    monkeypatch.setattr(browser_target.Path, "is_file", touched)
    monkeypatch.setattr(browser_target.Path, "is_dir", touched)
    monkeypatch.setattr(attachments.os.path, "isabs", lambda _path: True)
    monkeypatch.setattr(attachments.os.path, "islink", touched)
    monkeypatch.setattr(attachments.os.path, "isfile", touched)
    with pytest.raises(TargetError, match="another computer"):
        resolve(path)
    assert browser_target.resolve_local_file_or_dir(path) is None
    quoted = path.replace("\\", "\\\\")
    assert attachments.mentioned_images(f'@"{quoted}"') == []
    assert openrouter_tools.outside_target("Read", {"path": path}, "/work") == path


def test_a_folder_containing_the_home_frees_nothing(tmp_path, monkeypatch):
    import os

    home = os.path.realpath(os.path.expanduser("~"))
    for cwd in (os.path.splitdrive(home)[0] + os.sep, os.path.dirname(home), home):
        assert free_roots(cwd) == free_roots(""), cwd


@pytest.mark.parametrize("text", [
    "http://evil.com\\@localhost/", "file:///a%00b", "http://x.com/a b", "helios-file://unknown/x",
])
def test_addresses_python_and_webkit_would_read_differently_are_refused(text):
    with pytest.raises(TargetError):
        resolve(text)
