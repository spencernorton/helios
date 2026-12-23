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
import traceback
from datetime import datetime, timezone
from pathlib import Path

MAC = sys.platform == "darwin"
MODEL = "claude-opus-5-6"  # Helios looks for the models it can offer inside the program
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
input { font: inherit; border: 1px solid #c9cfc4; border-radius: 10px; padding: 12px 16px }
</style>
<header>Sprout</header>
<main><div class="late">Water the basil <b>Overdue</b></div><div>Repot the fern <b>Today</b></div>
<div>Order seed trays <b>Friday</b></div><div>Label the herb shelf <b id="last"></b></div>
<input placeholder="Add a task"></main>
<script src="./preview.js"></script>
"""

CONTRAST_PAGE = """\
<style>
main { background: #fff; color: #23281f; border-radius: 10px; padding: 3px 18px; font: 15px system-ui }
p { display: flex; margin: 0; padding: 12px 0 } p + p { border-top: 1px solid #e4e6e0 }
b { margin-left: auto } i { width: 90px; text-align: right; color: #5d6a58; font-style: normal }
</style>
<main><p>Repot the fern <b style="color: #a3ad9d">Today</b> <i>2.3 : 1</i></p>
<p>Repot the fern <b style="color: #5d6a58">Today</b> <i>5.7 : 1</i></p></main>
"""
CONTRAST = f"""\
The dates were too light to read on white. A darker shade of the same green passes:

```helios
{json.dumps({"type": "html", "title": "Before and after", "height": 140, "open": True, "html": CONTRAST_PAGE})}
```

I changed it in `preview.html`. Nothing else needed a new colour.
"""

SESSIONS = (  # request, who answered (the transcript's version marker), minutes ago
    ("Why does sync keep retrying when I am offline?", "helios-codex", 48),
    ("Draft the release notes for Sprout 1.4", "2.1.300", 130),
    ("Move the toolbar icons to SVG", "helios-gemini", 60 * 21),
    ("Check the colours against contrast rules", "2.1.300", 60 * 27),
    ("Plan keyboard shortcuts for the task list", "2.1.300", 60 * 50),
)
OTHERS = "1b6e6f52-6a3c-4c5e-9d0b-1f4f7d2b9c1"  # and their number: the ids of these sessions


def transcript(path: Path, cwd: Path, version: str, minutes_ago: float, turns: list[tuple[str, object]]) -> None:
    end = time.time() - minutes_ago * 60
    records = []
    for number, (role, content) in enumerate(turns):
        moment = datetime.fromtimestamp(end - 40 * (len(turns) - number), timezone.utc)
        message = {"role": role, "content": content}
        if role == "assistant":
            message |= {"id": f"msg_{number}", "type": "message", "model": MODEL,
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
        answer = CONTRAST if "contrast" in request else "Done."
        transcript(folder / f"{OTHERS}{number}.jsonl", project, version, minutes_ago, [
            ("user", request), ("assistant", [{"type": "text", "text": answer}]),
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
        stand_in.write_text(f'#!/bin/sh\n# {MODEL}\n[ "$1" = --version ] && echo "2.1.300 (Claude Code)" || echo "{FLAGS}"\n')
        stand_in.chmod(0o755)
    else:
        (programs / "claude.cmd").write_text(
            f'@rem {MODEL}\n@if "%~1"=="--version" (echo 2.1.300 ^(Claude Code^)) else (echo {FLAGS})\n'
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


def on_screen(window, x: float, y: float):
    """Where a place in the window is on a Windows screen."""
    from ctypes import byref, windll, wintypes

    from helios.app import native

    scale, (left, top) = window.get_surface().get_scale(), window.get_surface_transform()
    place = wintypes.POINT(round((left + x) * scale), round((top + y) * scale))
    windll.user32.ClientToScreen(wintypes.HWND(native.handle(window)), byref(place))
    return place


def photograph(window, target: Path) -> None:
    """The window on its own, next to a picture of the whole screen."""
    from helios.app import native

    screen = target.with_name(f"{target.stem}-screen.png")
    photograph_screen(screen)
    if MAC:
        number = str(native.handle(window).windowNumber())
        subprocess.run(["/usr/sbin/screencapture", "-x", "-o", "-l", number, str(target)], check=True, timeout=20)
        return
    from gi.repository import GdkPixbuf

    picture = GdkPixbuf.Pixbuf.new_from_file(str(screen))
    start, end = on_screen(window, 0, 0), on_screen(window, window.get_width(), window.get_height())
    left, top = max(start.x, 0), max(start.y, 0)
    width, height = min(end.x, picture.get_width()) - left, min(end.y, picture.get_height()) - top
    picture.new_subpixbuf(left, top, width, height).savev(str(target), "png", [], [])


def widen_screen() -> None:
    """A Windows build machine starts with 1024 by 768 pixels."""
    import ctypes
    import struct

    mode = ctypes.create_string_buffer(220)  # a DEVMODEW
    struct.pack_into("<HHI", mode, 68, 220, 0, 0x180000)  # only its width and height count
    for size in ((1920, 1080), (1600, 900), (1440, 900), (1280, 1024)):
        struct.pack_into("<II", mode, 172, *size)
        if ctypes.windll.user32.ChangeDisplaySettingsW(mode, 0) == 0:
            print("The screen now has", *size)
            return
    print("The screen keeps its size")


def open_normally(pictures: Path, app: Path) -> None:
    """The way a new owner opens it: no sessions, no agent installed."""
    log = Path.home() / ".helios" / "logs" / "helios.log"
    log.unlink(missing_ok=True)
    if MAC:
        subprocess.run(["open", str(app)], check=True)
        running, leave = ["pgrep", "-x", "Helios"], ["osascript", "-e", 'quit app "Helios"']
    else:
        link = Path(os.environ["APPDATA"], "Microsoft/Windows/Start Menu/Programs/Helios.lnk")
        os.startfile(link)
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
    if not MAC:  # macOS itself never opens an app twice
        os.startfile(link)
        time.sleep(6)
        shown = subprocess.run(running, capture_output=True, text=True).stdout
        assert shown.count("Helios.exe") == 1, f"A second start did not find the open window:\n{shown}"
    subprocess.run(leave, check=True, timeout=30)
    wait("Helios did not quit", lambda: "Helios" not in subprocess.run(
        [*running, *(["-l"] if MAC else [])], capture_output=True, text=True).stdout)
    assert "CRITICAL" not in said() and "Traceback" not in said(), said()


def main() -> None:
    if not hasattr(sys, "_MEIPASS"):
        app, pictures = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
        pictures.mkdir(parents=True, exist_ok=True)
        open_normally(pictures, app)
        if not MAC:
            widen_screen()
        again = "import runpy, sys; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
        program = app / "Contents" / "MacOS" / "Helios" if MAC else app
        try:
            done = subprocess.run([program, "-ISc", again, __file__, pictures], timeout=200, text=True,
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


# Each check is a generator. What it yields is how many milliseconds the app runs
# before the check goes on.


def wait_for(what: str, ready):
    end = time.monotonic() + 20
    while not ready():
        assert time.monotonic() < end, f"{what}: still not after 20 seconds"
        yield 100


def widgets(root):
    queue = [root]
    while queue:
        widget = queue.pop()
        yield widget
        child = widget.get_first_child()
        while child is not None:
            queue.append(child)
            child = child.get_next_sibling()


def ask(view, script: str):
    answers = []
    view.evaluate_javascript(script, -1, None, None, None, lambda page, result: answers.append(
        page.evaluate_javascript_finish(result).to_string()))
    yield from wait_for("An answer from the page", lambda: answers)
    return answers[0]


def shows_a_session(window, _project, shoot):
    from gi.repository import Gtk, GtkSource

    from helios.app import apply_color_scheme

    yield from wait_for("The reply", lambda: any(
        "Overdue" in label.get_text() for label in widgets(window._transcript) if isinstance(label, Gtk.Label)))
    yield 1500
    shoot("chat-dark")
    code = next(view.get_buffer() for view in widgets(window._transcript) if isinstance(view, GtkSource.View))
    assert code.get_start_iter().get_tags(), "The code in the reply has no colours"
    window.activate_action("win.toggle-context", None)
    yield 1500
    shoot("changes-dark")
    apply_color_scheme("light")
    yield 900
    shoot("changes-light")
    window.activate_action("win.toggle-context", None)
    yield 900
    shoot("chat-light")
    apply_color_scheme("dark")


def keeps_a_draft(window, _project, _shoot):
    window._composer.set_text("Synthetic draft")
    assert window._composer.current_text() == "Synthetic draft"
    window._composer.set_text("")
    yield 0


def starts_agents_clean(_window, _project, _shoot):
    """An agent must not see the libraries the app carries."""
    from gi.repository import Gio

    from helios.backend.process import child_registry, env_scrub

    launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.STDOUT_PIPE)
    env_scrub.scrub_helios_env(launcher)
    argv, own_session = child_registry.own_session_argv(["/usr/bin/env"] if MAC else ["cmd.exe", "/c", "set"])
    _done, seen, _errors = launcher.spawnv(argv).communicate_utf8(None, None)
    assert own_session and "PATH=" in seen.upper() and getattr(sys, "_MEIPASS", "\0") not in seen, seen
    yield 0


def open_page(window, project: Path):
    window._open_in_pane(str(project / "preview.html"))
    view = window._browser.get_visible_child()._selected_view()
    yield from wait_for("The page", lambda: not view.is_loading() and view.get_title() == "Sprout")
    yield 1200
    return view


def shows_a_page(window, project, shoot):
    yield from open_page(window, project)
    shoot("browser-dark")
    window.activate_action("win.toggle-browser", None)


def lets_agents_use_the_page(window, project, _shoot):
    """Through the program that an agent's CLI starts."""
    from helios.backend import browser_tools

    yield from open_page(window, project)
    entry = browser_tools.server_entry(str(project), "Claude", scope=window._browser.scope)
    agent = subprocess.Popen(
        [entry["command"], *entry["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    agent.stdin.write(json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "browser_read", "arguments": {}},
    }) + "\n")
    agent.stdin.close()
    yield from wait_for("The agent's browser tool", lambda: agent.poll() is not None)
    said = agent.stdout.read()
    assert "Water the basil" in said, f"An agent could not read the page: {said}"
    window.activate_action("win.toggle-browser", None)


def previews_html_in_a_reply(window, _project, shoot):
    from gi.repository import Gio, GLib

    Gio.Application.get_default().activate_action("focus-session", GLib.Variant("s", f"{OTHERS}3"))
    pages: list = []
    yield from wait_for("The preview", lambda: pages.extend(
        card._webview for card in widgets(window._transcript) if type(card).__name__ == "HtmlPreviewCard") or pages)
    yield from wait_for("The preview's page", lambda: not pages[0].is_loading())
    yield 1200
    shoot("inline-preview")
    shown = yield from ask(pages[0], "document.body.innerText")
    assert "5.7 : 1" in shown, shown


def says_what_it_is(window, _project, _shoot):
    from gi.repository import Adw, Gio

    Gio.Application.get_default().activate_action("about", None)
    yield 700
    dialog = window.get_visible_dialog()
    assert isinstance(dialog, Adw.AboutDialog), "The About action did not open its dialog"
    dialog.close()
    yield from wait_for("About closes", lambda: window.get_visible_dialog() is None)


def turns_translucent(window, _project, shoot):
    from helios.app import apply_color_scheme, apply_glass

    apply_glass(window, True)
    yield 900
    shoot("glass-dark")
    apply_color_scheme("light")
    yield 900
    shoot("glass-light")
    apply_color_scheme("dark")
    apply_glass(window, False)


def runs_a_shell(window, _project, shoot):
    from gi.repository import Vte

    window.activate_action("win.toggle-context", None)
    window._right_stack.set_visible_child_name("terminal")
    yield 1500
    terminal = window._terminal._selected_terminal()
    terminal.feed_child(b"git status --short; expr 6 '*' 7\n")
    yield from wait_for("The shell's answer", lambda: "\n42" in terminal.get_text_range_format(
        Vte.Format.TEXT, 0, 0, 40, 200)[0])
    shoot("terminal-dark")
    window.activate_action("win.toggle-context", None)


def fills_the_menu_bar(_window, _project, _shoot):
    from AppKit import NSApp

    menus = {item.title(): item.submenu() for item in NSApp.mainMenu().itemArray()}
    assert list(menus)[1:] == ["File", "Edit", "View", "Chat", "Window"], list(menus)
    keys = {item.title(): item.keyEquivalent() for item in menus["Edit"].itemArray()}
    assert keys["Select All"] == "a" and keys["Paste"] == "v", keys
    yield 0


# The rest needs the real mouse, keyboard and screen.

LETTERS = "asdfhgzxcv\0bqweryt"  # in the order of a Mac keyboard's key codes


def click(window, x: float, y: float) -> None:
    if MAC:
        from AppKit import NSApp, NSEvent, NSProcessInfo

        from helios.app import native

        target, (left, top) = native.handle(window), window.get_surface_transform()
        place = left + x, target.contentView().frame().size.height - top - y
        for kind in (1, 2):  # the left button goes down, and up
            press = NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_  # noqa: E501
            NSApp.postEvent_atStart_(press(
                kind, place, 0, NSProcessInfo.processInfo().systemUptime(), target.windowNumber(), None, 0, 1, 1), False)
        return
    from ctypes import windll

    place = on_screen(window, x, y)
    windll.user32.SetCursorPos(place.x, place.y)
    for action in (2, 4):  # the left button goes down, and up
        windll.user32.mouse_event(action, 0, 0, 0, 0)


def press_keys(window, text: str, *, command: bool = False) -> None:
    """``command`` holds the key for shortcuts: Command on a Mac, Ctrl on Windows."""
    if MAC:
        from AppKit import NSApp, NSEvent, NSProcessInfo

        from helios.app import native

        for letter in text:
            for kind in (10, 11):  # the key goes down, and up
                key = NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_  # noqa: E501
                NSApp.postEvent_atStart_(key(
                    kind, (0, 0), command << 20, NSProcessInfo.processInfo().systemUptime(),
                    native.handle(window).windowNumber(), None, letter, letter, False, LETTERS.index(letter)), False)
        return
    from ctypes import windll

    keys = [windll.user32.VkKeyScanW(ord(letter)) & 0xFF for letter in text]
    order = [(key, up) for key in keys for up in (0, 2)]
    for key, up in [(0x11, 0), *order, (0x11, 2)] if command else order:
        windll.user32.keybd_event(key, windll.user32.MapVirtualKeyW(key, 0), up, 0)


def takes_clicks_and_keys(window, project, shoot):
    """Words go where the last click was: into the page, then into the message box."""
    view = yield from open_page(window, project)

    def field_has(word: str):
        end, text = time.monotonic() + 5, None
        while text != word:
            assert time.monotonic() < end, f"The page's field has {text!r}, not {word!r}"
            yield 200
            text = yield from ask(view, "document.querySelector('input').value")

    middle = yield from ask(view, "const box = document.querySelector('input').getBoundingClientRect();"
                                  "`${box.x + box.width / 2} ${box.y + box.height / 2}`")
    x, y = map(float, middle.split())
    _found, page = view.compute_bounds(window)
    click(window, page.get_x() + x, page.get_y() + y)
    yield 500
    press_keys(window, "water")
    yield from field_has("water")
    press_keys(window, "a", command=True)
    yield 300
    press_keys(window, "seeds")
    yield from field_has("seeds")
    shoot("typed")

    box = window._composer._textview
    _found, area = box.compute_bounds(window)
    click(window, area.get_x() + area.get_width() / 2, area.get_y() + area.get_height() / 2)
    yield 500
    for word in ("tree", "grass"):  # the second replaces the first
        press_keys(window, word)
        yield from wait_for(f"{word!r} in the message box", lambda: window._composer.current_text() == word)
        press_keys(window, "a", command=True)
        yield 300
    window._composer.set_text("")
    yield from field_has("seeds")
    window.activate_action("win.toggle-browser", None)


def notifies(_window, _project, shoot):
    from gi.repository import Gio

    note = Gio.Notification.new("Claude finished")
    note.set_body("Show tasks with a due date first is ready for your next message.")
    Gio.Application.get_default().send_notification("demo", note)
    yield 2500
    shoot("notification")
    Gio.Application.get_default().withdraw_notification("demo")


def picks_a_folder(window, _project, shoot):
    if MAC:
        from AppKit import NSApp, NSOpenPanel

        def picker():
            return next((w for w in NSApp.windows() if w.isKindOfClass_(NSOpenPanel) and w.isVisible()), None)
    else:
        from ctypes import windll

        def picker():
            return windll.user32.FindWindowW("#32770", "Choose a working directory for the new chat")
    window.activate_action("win.new-chat-folder", None)
    yield from wait_for("The folder picker", picker)
    yield 2000
    shoot("folder-picker")
    if MAC:
        picker().cancel_(None)
    else:
        windll.user32.PostMessageW(picker(), 0x0111, 2, 0)  # its Cancel button
    yield from wait_for("The folder picker closes", lambda: not picker())


def signs_in_from_a_terminal(window, project, shoot):
    from helios.backend import accounts, model_catalog

    finished = project / "signed in"
    opened, said = accounts.launch(model_catalog.PROVIDER_ANTHROPIC, "sign-in", completion=finished)
    assert opened, said
    yield from wait_for("The sign-in command ends in its terminal", finished.exists)
    yield 1500
    shoot("terminal-window")
    if MAC:
        subprocess.run(["pkill", "-x", "Terminal"], check=True)
    else:
        press_keys(window, "\r")


CHECKS = [shows_a_session, keeps_a_draft, starts_agents_clean, shows_a_page, lets_agents_use_the_page,
          previews_html_in_a_reply, says_what_it_is]
CHECKS += [turns_translucent, runs_a_shell, fills_the_menu_bar] if MAC else []
ON_SCREEN = [takes_clicks_and_keys, notifies, picks_a_folder, signs_in_from_a_terminal]


def run(project: Path, pictures: Path) -> None:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Gio, GLib

    import helios
    from helios import log
    from helios.__main__ import main as launch
    from helios.backend import ui_state

    log.setup()
    log.install_excepthook()
    ui_state.store().set("color_scheme", "dark")
    ui_state.store().set("model", MODEL)
    print("Helios", helios.__version__, "from", helios.__file__, flush=True)
    passed: list[str] = []
    failures: list[str] = []

    def failed(where: str, error: BaseException) -> None:
        failures.append(where)
        print(f"FAILED {where}:", *traceback.format_exception(error), flush=True)

    previous_hook, sys.excepthook = sys.excepthook, lambda _kind, error, _tb: failed("While the app ran", error)

    def steps():
        from helios.main_window import MainWindow

        while not isinstance(window := Gio.Application.get_default().props.active_window, MainWindow):
            yield 100
        yield from wait_for("The main window", window.get_mapped)
        if MAC:
            from AppKit import NSApplication

            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        for check in CHECKS + ON_SCREEN:
            name = check.__name__
            try:
                yield from check(window, project, lambda picture: photograph(window, pictures / f"{picture}.png"))
                passed.append(name)
                print("passed", name, flush=True)
            except Exception as error:  # noqa: BLE001  the other checks still say something
                failed(name, error)
                photograph_screen(pictures / f"failed-{name}.png")

    running = steps()

    def advance() -> bool:
        try:
            GLib.timeout_add(next(running), advance)
        except StopIteration:
            Gio.Application.get_default().activate_action("quit", None)
        except Exception as error:  # noqa: BLE001  any failure must end the run
            failed("Opening", error)
            Gio.Application.get_default().quit()
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(100, advance)
    sys.argv = ["helios"]
    status = launch()
    sys.excepthook = previous_hook
    print(len(passed), "checks passed. Failed:", ", ".join(failures) or "none")
    sys.exit(status or bool(failures) or len(passed) < len(CHECKS + ON_SCREEN))


if __name__ == "__main__":
    main()
