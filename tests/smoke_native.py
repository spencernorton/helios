"""Open an installed Mac or Windows app, check it and photograph it.

    python3 tests/smoke_native.py <Helios.app or Helios.exe> <pictures folder>

It opens twice: the way a new owner opens it, then with fictional sessions,
driven by this same file, which the app runs with the Python inside it. Both
happen on the whole screen, so this is for a machine that nobody is using.

The second run has a throwaway home folder, and ``claude`` is a stand-in that only
answers ``--version`` and ``--help``: no provider command or model request is sent.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

MAC = sys.platform == "darwin"
FLAGS = (
    "--effort --max-budget-usd --forward-subagent-text --permission-mode --resume "
    "--allow-dangerously-skip-permissions --include-partial-messages"
)

TASKS = '''\
"""Tasks and the order they are shown in."""

from dataclasses import dataclass
from datetime import date


@dataclass
class Task:
    title: str
    due: date | None = None
    done: bool = False


def in_order(tasks: list[Task]) -> list[Task]:
    return sorted(tasks, key=lambda task: task.title)
'''
TASKS_NOW = TASKS.replace(
    "def in_order(tasks: list[Task]) -> list[Task]:\n    return sorted(tasks, key=lambda task: task.title)\n",
    '''def is_overdue(task: Task, today: date) -> bool:
    return task.due is not None and task.due < today and not task.done


def in_order(tasks: list[Task]) -> list[Task]:
    """Earliest due date first. Tasks without a date come last."""
    return sorted(tasks, key=lambda task: (task.due or date.max, task.title))
''',
)
REPLY = """\
Tasks with a due date now come first, and overdue ones are easy to spot.

| Task | Before | Now |
|---|---|---|
| Due today | Mixed in by name | At the top |
| Overdue | Looked like any other | Marked **Overdue** |
| No date | Mixed in by name | At the end |

```python
def in_order(tasks: list[Task]) -> list[Task]:
    return sorted(tasks, key=lambda task: (task.due or date.max, task.title))
```

All 14 tests pass. Open **Changes** to review the diff before you commit.
"""
PREVIEW = """\
<!doctype html><meta charset="utf-8"><title>Sprout</title>
<style>
body { font: 15px system-ui; margin: 0; background: #f6f5f1; color: #23281f }
header { background: #2f6b43; color: #fff; padding: 22px 26px; font-size: 21px; font-weight: 650 }
main { padding: 20px 26px; display: grid; gap: 10px }
div { background: #fff; border-radius: 10px; padding: 13px 16px; display: flex; box-shadow: 0 1px 2px #0002 }
b { margin-left: auto; font-weight: 600; color: #5d6a58 } .late b { color: #b3261e }
</style>
<header>Sprout</header>
<main><div class="late">Water the basil <b>Overdue</b></div><div>Repot the fern <b>Today</b></div>
<div>Order seed trays <b>Friday</b></div><div>Label the herb shelf <b id="last"></b></div></main>
<script src="./preview.js"></script>
"""

SESSIONS = (  # request, who answered (the transcript's version marker), minutes ago
    ("Why does sync keep retrying when I am offline?", "helios-codex", 48),
    ("Draft the release notes for Sprout 1.4", "2.1.300", 130),
    ("Move the toolbar icons to SVG", "2.1.300", 60 * 21),
    ("Check the colours against contrast rules", "helios-gemini", 60 * 27),
    ("Plan keyboard shortcuts for the task list", "2.1.300", 60 * 50),
)


def transcript(path: Path, cwd: Path, version: str, minutes_ago: float, turns: list[tuple[str, object]]) -> None:
    end = time.time() - minutes_ago * 60
    records = []
    for number, (role, content) in enumerate(turns):
        moment = datetime.fromtimestamp(end - 40 * (len(turns) - number), timezone.utc)
        message = {"role": role, "content": content}
        if role == "assistant":
            message |= {"id": f"msg_{number}", "type": "message", "model": "claude-opus-5-6",
                        "usage": {"input_tokens": 9, "output_tokens": 300, "cache_read_input_tokens": 41_000}}
        records.append({
            "type": role, "message": message, "uuid": f"{path.stem}-{number}", "cwd": str(cwd), "version": version,
            "sessionId": path.stem, "timestamp": moment.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        })
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    os.utime(path, (end, end))


def demo(home: Path) -> Path:
    """A fictional home folder: one small project, its sessions and a stand-in agent."""
    project = home / "Projects" / "sprout"
    (project / "sprout").mkdir(parents=True)
    source = project / "sprout" / "tasks.py"
    source.write_text(TASKS, encoding="utf-8")
    (project / "README.md").write_text("# Sprout\n\nA small task list for people with plants.\n", encoding="utf-8")
    git = ["git", "-c", "user.name=Alex", "-c", "user.email=alex@example.com", "-c", "commit.gpgsign=false"]
    for command in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-q", "-m", "Start"]):
        subprocess.run([*git, *command], cwd=project, check=True, timeout=30)
    source.write_text(TASKS_NOW, encoding="utf-8")
    (project / "preview.html").write_text(PREVIEW, encoding="utf-8")
    (project / "preview.js").write_text("document.getElementById('last').textContent = 'No date';", encoding="utf-8")

    folder = home / ".claude" / "projects" / "sprout"
    folder.mkdir(parents=True)

    def tool(name: str, use: str, **given: str) -> dict:
        return {"type": "tool_use", "id": use, "name": name, "input": given}

    def result(use: str, text: str) -> list[dict]:
        return [{"type": "tool_result", "tool_use_id": use, "content": text}]

    old, new = TASKS[TASKS.index("def in_order"):], TASKS_NOW[TASKS_NOW.index("def is_overdue"):]
    transcript(folder / "0a5e6f52-6a3c-4c5e-9d0b-1f4f7d2b9c10.jsonl", project, "2.1.300", 1.5, [
        ("user", "Show tasks with a due date first, and mark the overdue ones."),
        ("assistant", [
            {"type": "text", "text": "I'll read how tasks are ordered today, then change it."},
            tool("Read", "toolu_1", file_path=str(source)),
        ]),
        ("user", result("toolu_1", TASKS)),
        ("assistant", [tool("Edit", "toolu_2", file_path=str(source), old_string=old, new_string=new)]),
        ("user", result("toolu_2", "The file has been updated.")),
        ("assistant", [tool("Bash", "toolu_3", command="pytest -q", description="Run the tests")]),
        ("user", result("toolu_3", "..............\n14 passed in 0.21s")),
        ("assistant", [{"type": "text", "text": REPLY}]),
    ])
    for number, (request, version, minutes_ago) in enumerate(SESSIONS):
        transcript(folder / f"1b6e6f52-6a3c-4c5e-9d0b-1f4f7d2b9c1{number}.jsonl", project, version, minutes_ago, [
            ("user", request), ("assistant", [{"type": "text", "text": "Done."}]),
        ])
    return project


def isolate(root: Path, home: Path) -> None:
    os.environ["HOME"] = os.environ["USERPROFILE"] = str(home)
    for name in ("HELIOS_STATE_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        os.environ[name] = str(root / name.lower())
        (root / name.lower()).mkdir()
    for name in ("CLAUDE_HOME", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY"):
        os.environ.pop(name, None)
    programs = root / "bin"
    programs.mkdir()
    if MAC:
        stand_in = programs / "claude"
        stand_in.write_text(f'#!/bin/sh\n[ "$1" = --version ] && echo "2.1.300 (Claude Code)" || echo "{FLAGS}"\n')
        stand_in.chmod(0o755)
    else:
        (programs / "claude.cmd").write_text(
            f'@if "%~1"=="--version" (echo 2.1.300 ^(Claude Code^)) else (echo {FLAGS})\n'
        )
    os.environ["PATH"] = f"{programs}{os.pathsep}{os.environ['PATH']}"


WINDOWS_SCREEN = """
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$screen = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$picture = New-Object System.Drawing.Bitmap $screen.Width, $screen.Height
[System.Drawing.Graphics]::FromImage($picture).CopyFromScreen(0, 0, 0, 0, $screen.Size)
$picture.Save('{}')
"""


def photograph_screen(target: Path) -> None:
    command = ["/usr/sbin/screencapture", "-x", str(target)] if MAC else [
        "powershell.exe", "-NoProfile", "-Command", WINDOWS_SCREEN.replace("{}", str(target))]
    subprocess.run(command, check=True, timeout=60)


def photograph(window, target: Path) -> None:
    """The window on its own, next to a picture of the whole screen."""
    from helios.app import native

    screen = target.with_name(f"{target.stem}-screen.png")
    photograph_screen(screen)
    if MAC:
        number = str(native.handle(window).windowNumber())
        subprocess.run(["/usr/sbin/screencapture", "-x", "-o", "-l", number, str(target)], check=True, timeout=20)
        return
    from ctypes import byref, windll, wintypes

    from gi.repository import GdkPixbuf

    box = wintypes.RECT()
    # 9 is DWMWA_EXTENDED_FRAME_BOUNDS: the window without its shadow.
    windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(native.handle(window)), 9, byref(box), 16)
    picture = GdkPixbuf.Pixbuf.new_from_file(str(screen))
    left, top = max(box.left, 0), max(box.top, 0)
    width, height = min(box.right, picture.get_width()) - left, min(box.bottom, picture.get_height()) - top
    picture.new_subpixbuf(left, top, width, height).savev(str(target), "png", [], [])


def open_normally(pictures: Path, app: Path) -> None:
    """The way a new owner opens it: no sessions, no agent installed."""
    log = Path.home() / ".helios" / "logs" / "helios.log"
    log.unlink(missing_ok=True)
    if MAC:
        subprocess.run(["open", str(app)], check=True)
        running, leave = ["pgrep", "-x", "Helios"], ["osascript", "-e", 'quit app "Helios"']
    else:
        os.startfile(Path(os.environ["APPDATA"], "Microsoft/Windows/Start Menu/Programs/Helios.lnk"))
        running, leave = ["tasklist", "/FI", "IMAGENAME eq Helios.exe"], ["taskkill", "/IM", "Helios.exe"]

    def said() -> str:
        return log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""

    def wait(what: str, done) -> None:
        end = time.monotonic() + 60
        while not done():
            if time.monotonic() > end:
                photograph_screen(pictures / "first-start-failed.png")
                raise TimeoutError(f"{what}. The log says:\n{said()}")
            time.sleep(0.5)

    wait("Helios did not open its window", lambda: "model catalog" in said())
    time.sleep(4)
    photograph_screen(pictures / "first-start.png")
    subprocess.run(leave, check=True, timeout=30)
    wait("Helios did not quit", lambda: "Helios" not in subprocess.run(
        [*running, *(["-l"] if MAC else [])], capture_output=True, text=True).stdout)
    assert "CRITICAL" not in said() and "Traceback" not in said(), said()


def main() -> None:
    if not hasattr(sys, "_MEIPASS"):
        app, pictures = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
        pictures.mkdir(parents=True, exist_ok=True)
        open_normally(pictures, app)
        again = "import runpy, sys; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
        program = app / "Contents" / "MacOS" / "Helios" if MAC else app
        try:
            done = subprocess.run([program, "-ISc", again, __file__, pictures], timeout=150, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
        except subprocess.TimeoutExpired as error:
            photograph_screen(pictures / "failed.png")
            sys.exit(f"Not finished after {error.timeout} seconds. It said:\n{error.stdout}")
        print(done.stdout)
        sys.exit(done.returncode)
    demonstrate(Path(sys.argv[1]))


def demonstrate(pictures: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="helios-native-", ignore_cleanup_errors=True) as temporary:
        root = Path(temporary)
        # A build machine can offer a home with an ordinary name for the pictures.
        home = Path(os.environ.get("HELIOS_DEMO_HOME") or root / "home")
        home.mkdir(exist_ok=True)
        isolate(root, home)
        run(demo(home), pictures)


def run(project: Path, pictures: Path) -> None:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib

    import helios
    from helios import log
    from helios.__main__ import main as launch
    from helios.app import apply_color_scheme
    from helios.backend import browser_tools, ui_state
    from helios.backend.process import child_registry, env_scrub

    log.setup()
    log.install_excepthook()
    store = ui_state.store()
    store.set("color_scheme", "dark")
    failures: list[str] = []
    passed: list[str] = []

    def application():
        return Gio.Application.get_default()

    def quit_with(error: object) -> None:
        failures.append(f"{type(error).__name__}: {error}")
        if application():
            application().quit()

    previous_hook, sys.excepthook = sys.excepthook, lambda _kind, value, _tb: quit_with(value)

    def shoot(window, name: str) -> None:
        photograph(window, pictures / f"{name}.png")

    def steps(window):
        """Each yield hands control back to the app; False means "not ready, ask me again"."""
        from helios.main_window import MainWindow

        assert isinstance(window, MainWindow), "The normal main window did not launch"
        if MAC:
            from AppKit import NSApplication

            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        while "Overdue" not in transcript_text(window):
            yield False
        passed.append("fictional session shown")
        yield 1500
        shoot(window, "chat-dark")

        window.activate_action("win.toggle-context", None)
        yield 1500
        shoot(window, "changes-dark")
        apply_color_scheme("light")
        yield 900
        shoot(window, "changes-light")
        window.activate_action("win.toggle-context", None)
        yield 900
        shoot(window, "chat-light")
        apply_color_scheme("dark")

        window._composer.set_text("Synthetic draft")
        assert window._composer.current_text() == "Synthetic draft"
        window._composer.set_text("")
        passed.append("message box")

        # The way an agent is started: it must not see the libraries the app carries.
        launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.STDOUT_PIPE)
        env_scrub.scrub_helios_env(launcher)
        argv, own_session = child_registry.own_session_argv(["/usr/bin/env"] if MAC else ["cmd.exe", "/c", "set"])
        _done, seen, _errors = launcher.spawnv(argv).communicate_utf8(None, None)
        assert own_session and "PATH=" in seen.upper() and getattr(sys, "_MEIPASS", "\0") not in seen, seen
        passed.append("clean environment for agents")

        if window._browser.available:
            window._open_in_pane(str(project / "preview.html"))
            view = window._browser.get_visible_child()._selected_view()
            while view.is_loading() or view.get_title() != "Sprout":
                yield False
            yield 1200
            shoot(window, "browser-dark")

            # The program an agent's CLI starts to reach the pane.
            entry = browser_tools.server_entry(str(project), "Claude", scope=window._browser.scope)
            agent = subprocess.Popen(
                [entry["command"], *entry["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
            )
            agent.stdin.write(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "browser_read", "arguments": {}},
            }) + "\n")
            agent.stdin.close()
            while agent.poll() is None:
                yield False
            said = agent.stdout.read()
            assert "Water the basil" in said, f"An agent could not read the page: {said}"
            passed.append("browser tools for agents")
            window.activate_action("win.toggle-browser", None)
            passed.append("browser pane")
        if window._terminal.available:
            window.activate_action("win.toggle-context", None)
            window._right_stack.set_visible_child_name("terminal")
            yield 1500
            shoot(window, "terminal-dark")
            window.activate_action("win.toggle-context", None)
            passed.append("terminal")

        application().activate_action("about", None)
        yield 700
        dialog = window.get_visible_dialog()
        assert isinstance(dialog, Adw.AboutDialog), "The About action did not open its dialog"
        dialog.close()
        while window.get_visible_dialog() is not None:
            yield False
        passed.append("About")
        application().activate_action("quit", None)

    running = []

    def advance() -> bool:
        try:
            if not running:
                window = application() and application().props.active_window
                if not window or not window.get_mapped():
                    return GLib.SOURCE_CONTINUE
                running.append(steps(window))
            wait = next(running[0], None)
        except Exception as error:  # noqa: BLE001  any failure must end the run
            quit_with(error)
            return GLib.SOURCE_REMOVE
        if wait is not None:
            GLib.timeout_add(wait or 100, advance)
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(100, advance)
    watchdog = GLib.timeout_add_seconds(75, lambda: quit_with(TimeoutError("not finished after 75 seconds")))
    sys.argv = ["helios"]
    status = launch()
    sys.excepthook = previous_hook
    GLib.source_remove(watchdog)
    assert status == 0 and "About" in passed and not failures, {"status": status, "passed": passed, "failures": failures}
    print(json.dumps({"version": helios.__version__, "package": helios.__file__, "passed": passed}, indent=2))


def transcript_text(window) -> str:
    from gi.repository import Gtk

    found, queue = [], [window._transcript]
    while queue:
        widget = queue.pop()
        if isinstance(widget, Gtk.Label):
            found.append(widget.get_text())
        child = widget.get_first_child()
        while child is not None:
            queue.append(child)
            child = child.get_next_sibling()
    return "\n".join(found)


if __name__ == "__main__":
    main()
