"""Open an installed Mac or Windows app, check it and photograph it.

    python3 tests/smoke_native.py <Helios.app or Helios.exe> <pictures folder>

It opens the way a new owner opens it, then once for each check with fictional
sessions, driven by this same file, which the app runs with the Python inside it.
All of it uses the whole screen, so this is for a machine that nobody is using.

The checks have a throwaway home folder, and ``claude`` is a stand-in with one
fixed answer: no provider command or model request is sent.
"""

from __future__ import annotations

import faulthandler
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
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

AGENT = """\
# The stand-in for Claude Code.
import json, os, signal, subprocess, sys

if "--version" in sys.argv:
    sys.exit(print("2.1.300 (Claude Code)"))
if "--help" in sys.argv:
    sys.exit(print(FLAGS))
if "--mcp-config" not in sys.argv:
    sys.exit(print("Signed in as Alice."))
# The last of the long values it is given: each has to arrive as it was sent.
json.loads(sys.argv[sys.argv.index("--mcp-config") + 1])["mcpServers"]


def say(**record):
    print(json.dumps(record | {"session_id": SESSION}), flush=True)


def interrupted(*_):
    open("interrupted", "w").close()
    sys.exit(1)

signal.signal(signal.SIGINT, interrupted)
for line in sys.stdin:
    asked = json.loads(line)
    if asked["type"] == "control_request" and asked["request"]["subtype"] == "interrupt":
        interrupted()
    elif asked["type"] == "control_request":
        say(type="control_response", response={
            "subtype": "success", "request_id": asked["request_id"], "response": {}})
    elif asked["type"] == "user":
        # Agents leave servers running, for example.
        subprocess.Popen([sys.executable, "-c", HELPER], stdin=-3, stdout=-3, stderr=-3)
        say(type="system", subtype="init", cwd=os.getcwd(), model=MODEL, tools=[])
        for event in [
            {"type": "message_start", "message": {"id": "msg_new", "role": "assistant", "model": MODEL, "content": []}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": ANSWER}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_stop"},
        ]:
            say(type="stream_event", event=event)
        if "take your time" in line:
            continue
        say(type="result", subtype="success", is_error=False, result=ANSWER, num_turns=1, duration_ms=900,
            total_cost_usd=0, usage={"input_tokens": 9, "output_tokens": 30})
"""
ANSWER = "Finished tasks now come last. All 15 tests pass."
SESSION = "0a5e6f52-6a3c-4c5e-9d0b-1f4f7d2b9c10"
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
{json.dumps({"type": "html", "title": "Before and after", "height": 150, "open": True, "html": CONTRAST_PAGE})}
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


def demo(home: Path) -> None:
    """A fictional home folder: one small project, its sessions and a stand-in agent."""
    stand_in(home / "bin")
    (home / "Desktop").mkdir()  # where Windows' folder picker starts
    project = home / "Projects" / "sprout"
    (project / "sprout").mkdir(parents=True)
    source = project / "sprout" / "tasks.py"
    source.write_text(TASKS, encoding="utf-8")
    (project / "README.md").write_text("# Sprout\n\nA small task list for people with plants.\n", encoding="utf-8")
    git = ["git", "-c", "user.name=Alice", "-c", "user.email=alice@example.com", "-c", "commit.gpgsign=false"]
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
    transcript(folder / f"{SESSION}.jsonl", project, "2.1.300", 1.5, [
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


def stand_in(programs: Path) -> None:
    programs.mkdir(parents=True)
    helper = f"import time\nwhile True:\n open({str(programs / 'helper')!r}, 'w').close()\n time.sleep(.1)"
    agent = programs / "agent.py"
    agent.write_text(f"{FLAGS=}\n{MODEL=}\n{ANSWER=}\n{SESSION=}\nHELPER={helper!r}\n{AGENT}", encoding="utf-8")
    if MAC:
        program = programs / "claude"
        program.write_text(f'#!/bin/sh\n# {MODEL}\nexec "{sys.executable}" "{agent}" "$@"\n', encoding="utf-8")
        program.chmod(0o755)
    else:  # as npm installs one
        (programs / "claude.cmd").write_text(
            f'@rem {MODEL}\n@"{sys.executable}" "%~dp0{agent.name}" %*\n', encoding="utf-8")


def isolate(root: Path, home: Path) -> None:
    os.environ["HOME"] = os.environ["USERPROFILE"] = str(home)
    for name in ("HELIOS_STATE_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        os.environ[name] = str(root / name.lower())
        (root / name.lower()).mkdir()
    for name in ("CLAUDE_HOME", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY"):
        os.environ.pop(name, None)
    os.environ["PATH"] = f"{home / 'bin'}{os.pathsep}{os.environ['PATH']}"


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


def in_front() -> tuple[str, str]:
    """The title and the kind of the window that gets the keys on Windows."""
    from ctypes import create_unicode_buffer, windll

    window, title, kind = windll.user32.GetForegroundWindow(), create_unicode_buffer(99), create_unicode_buffer(99)
    windll.user32.GetWindowTextW(window, title, 99)
    windll.user32.GetClassNameW(window, kind, 99)
    return title.value, kind.value


def press(*keys: int) -> None:
    """On Windows, all of them at the same time."""
    from ctypes import windll

    for key, up in [*((key, 0) for key in keys), *((key, 2) for key in reversed(keys))]:
        windll.user32.keybd_event(key, 0, up, 0)


def close_start_menu() -> None:
    """Windows 11 opens it by itself, over everything, for someone who signs in for the first time."""
    for _ in range(10):
        title, kind = in_front()
        print(f"In front: {title!r} ({kind})", flush=True)
        if kind != "Windows.UI.Core.CoreWindow":
            return
        press(0x1B)  # Escape
        time.sleep(1)


def open_normally(pictures: Path, app: Path) -> None:
    """The way a new owner opens it: no sessions, no agent installed."""
    log = Path.home() / ".helios" / "logs" / "helios.log"
    log.unlink(missing_ok=True)
    if MAC:
        subprocess.run(["open", "--env", "GSK_RENDERER=cairo", str(app)], check=True)  # as in macos.yml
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
    time.sleep(10)  # until the first picture is there
    photograph_screen(pictures / "first-start.png")
    if not MAC:  # macOS itself never opens an app twice
        def start(command: str) -> None:
            """As someone would: Windows lets a program come in front that its user has just started."""
            subprocess.run(["clip"], input=command, text=True, check=True)
            press(0x5B, 0x52)  # Windows+R
            wait("Windows did not ask what to run", lambda: in_front()[0] == "Run")
            press(0x11, 0x56)  # Ctrl+V
            press(0x0D)

        start("charmap")
        wait("No other window came in front", lambda: in_front()[0] == "Character Map")
        start(f'"{link}"')
        wait("A second start did not show the window", lambda: in_front()[0] == "Helios")
        subprocess.run(["taskkill", "/F", "/IM", "charmap.exe"], check=True)
        wait("A second start opened a second Helios", lambda: subprocess.run(
            running, capture_output=True, text=True).stdout.count("Helios.exe") == 1)
    subprocess.run(leave, check=True, timeout=30)
    wait("Helios did not quit", lambda: "Helios" not in subprocess.run(
        [*running, *(["-l"] if MAC else [])], capture_output=True, text=True).stdout)
    assert "CRITICAL" not in said() and "Traceback" not in said(), said()


def main() -> None:
    if hasattr(sys, "_MEIPASS"):
        demonstrate(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
        return
    app, pictures = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    pictures.mkdir(parents=True, exist_ok=True)
    failed = []
    if not MAC:
        close_start_menu()
    try:
        open_normally(pictures, app)
    except Exception as error:  # the other checks and their pictures still count
        print(f"--- open_normally: {type(error).__name__}: {error}", flush=True)
        failed.append("open_normally")
        subprocess.run(["pkill", "-x", "Helios"] if MAC else ["taskkill", "/F", "/IM", "Helios.exe", "/IM", "charmap.exe"])
    if not MAC:
        widen_screen()
    again = "import runpy, sys; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
    program = app / "Contents" / "MacOS" / "Helios" if MAC else app
    # Not among the system's temporary files: Helios lists no sessions from there.
    with tempfile.TemporaryDirectory(prefix="helios-native-", dir=Path.home(), ignore_cleanup_errors=True) as folder:
        # A build machine can offer a new home with an ordinary name for the pictures.
        home = Path(os.environ.get("HELIOS_DEMO_HOME") or folder)
        demo(home)
        for check in CHECKS + ON_SCREEN:  # in an app of its own, so that a crash hides nothing
            name = check.__name__
            try:
                done = subprocess.run([program, "-ISc", again, __file__, home, pictures, name], timeout=100, text=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
                said, status = done.stdout, done.returncode
            except subprocess.TimeoutExpired as error:
                photograph_screen(pictures / f"failed-{name}.png")
                said, status = error.stdout, "no end after 100 seconds"
            helper = home / "bin" / "helper"
            if helper.exists():
                time.sleep(2)
                if time.time() - helper.stat().st_mtime < 1:
                    status = status or "what the agent started still runs"
                helper.unlink()
            print(f"--- {name}: {status or 'passed'}\n{said}", flush=True)
            if status:
                failed.append(name)
    sys.exit(f"Failed: {', '.join(failed)}" if failed else 0)


def demonstrate(home: Path, pictures: Path, name: str) -> None:
    with tempfile.TemporaryDirectory(prefix="helios-native-", ignore_cleanup_errors=True) as state:
        isolate(Path(state), home)
        run(home / "Projects" / "sprout", pictures, globals()[name])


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
    from gi.repository import GtkSource

    from helios.app import apply_color_scheme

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


def shows(window, text: str, part=None) -> bool:
    from gi.repository import Gtk

    labels = (it for it in widgets(part or window._transcript) if isinstance(it, Gtk.Label))
    return any(text in label.get_text() for label in labels)


def runs_an_agent(window, _project, shoot):
    """What it started has to end with the app, which main() looks at."""
    window._composer.set_text("Put finished tasks last")
    window._composer._send_btn.emit("clicked")
    yield from wait_for("The agent's answer", lambda: shows(window, ANSWER))
    yield 900
    shoot("answer-dark")


def stops_an_agent(window, project, _shoot):
    """The agent has to end its turn by itself, which is when it saves it."""
    window._composer.set_text("Tidy up, and take your time")
    window._composer._send_btn.emit("clicked")
    yield from wait_for("The start of an answer", lambda: shows(window, ANSWER))
    window._composer._stop_btn.emit("clicked")
    yield from wait_for("The end of the turn", (project / "interrupted").exists)
    yield from wait_for("The button to send", lambda: not window._composer._stop_btn.get_visible())
    yield 500
    assert not shows(window, "exited with code", window)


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


ASKED: list[str] = []


def stand_in_for_github(server: socket.socket) -> None:
    """The app does not carry http.server."""
    while True:
        caller, _address = server.accept()
        with caller:
            caller.settimeout(2)  # a browser also opens connections that it does not use
            try:
                if asked := caller.recv(65536).decode():
                    ASKED.append(asked)
                    caller.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 23\r\n\r\n{"tag_name": "v99.0.0"}')
            except OSError:
                pass


def says_when_a_new_version_is_out(window, _project, shoot):
    """By itself after the start. The button opens the real browser, so this comes last."""
    from gi.repository import Gio

    yield from wait_for("The notice", lambda: shows(window, "Helios 99.0.0 is out", window._window_notice))
    yield 900
    shoot("new-version")
    Gio.Application.get_default().activate_action("preferences", None)
    yield from wait_for("Settings", lambda: window._settings_dialog)
    dialog = window._settings_dialog
    dialog.set_visible_page(dialog._settings_page)
    yield 900
    dialog._pool_row.grab_focus()  # further down, or the button to save would cover the switch
    yield 900
    shoot("new-version-setting")
    dialog.close()
    yield from wait_for("Settings closes", lambda: window.get_visible_dialog() is None)
    assert len(ASKED) == 1 and "User-Agent: Helios\r\n" in ASKED[0], ASKED
    window._window_notice._button.emit("clicked")
    yield from wait_for("The download page in the browser", lambda: any("Mozilla" in asked for asked in ASKED))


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


def has_the_systems_sidebar(window, _project, _shoot):
    """macOS draws the sidebar behind the session list (see dress() in mac.py). It
    has to end where the list ends, and go when the list goes."""
    item, side = window.system_split.splitViewItems()[0], window.system_split.splitView().arrangedSubviews()[0]
    paned = window.session_split

    seen = set()

    def matches() -> bool:
        x, box = paned.get_end_child().compute_bounds(window)[1].get_x(), side.frame()
        now = f"list to {x:g}, sidebar {box.origin.x:g} to {box.origin.x + box.size.width:g}, gone: {item.isCollapsed()}"
        if now not in seen:
            seen.add(now)
            print(now, flush=True)
        return not item.isCollapsed() and abs(box.origin.x + box.size.width - x) <= 1

    yield from wait_for("The system's sidebar beside the list", matches)
    paned.set_position(paned.get_position() + 60)
    yield from wait_for("The system's sidebar after a drag", matches)
    window.activate_action("win.toggle-sessions", None)
    yield from wait_for("No sidebar without a list", item.isCollapsed)
    window.activate_action("win.toggle-sessions", None)
    yield from wait_for("The sidebar again", matches)


def draws_every_part(window, _project, _shoot):
    """macOS shows a GTK window as tiles. Each must show its own part of the
    picture (see _set_opaque_region in mac.py), at every size the system gives."""
    from helios import mac
    from helios.app import apply_glass

    ns = mac.handle(window)
    room = ns.screen().visibleFrame()  # macOS shrinks what does not fit

    def check(after: str) -> None:
        layer = ns.contentView().layer()
        size, drawn = layer.bounds().size, 0
        for tile in layer.sublayers():
            place, shown = tile.frame(), tile.contentsRect().origin
            left, low = place.origin.x / size.width, place.origin.y / size.height
            if tile.affineTransform()[3] < 0:  # OpenGL draws upside down, Cairo does not
                low = 1 - low - place.size.height / size.height
            assert abs(shown.x - left) + abs(shown.y - low) < 1e-6, f"{after}: the tile at {place} shows {shown}"
            drawn += place.size.width * place.size.height
        assert drawn >= size.width * size.height, f"{after}: some of the window is not drawn"

    for glass in (False, True):
        apply_glass(window, glass)
        for share in (0.7, 0.95):
            wanted = round(room.size.width * share), round(room.size.height * share)
            ns.setFrame_display_((room.origin, wanted), True)
            yield 500
            taken = window.get_width(), window.get_height()
            assert taken == wanted, f"macOS made the window {wanted}, and it went to {taken}"
            check(f"{wanted}")
        for action in ("win.toggle-context", "win.toggle-context", "win.toggle-sessions", "win.toggle-sessions"):
            window.activate_action(action, None)
            yield 500
            check(action)
    apply_glass(window, False)


def runs_a_shell(window, _project, shoot):
    from gi.repository import Vte

    if MAC:  # an error here: the app lost its permission to compile patterns
        Vte.Regex.new_for_match("4+2", -1, 0x400).jit(1)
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
        for kind in (5, 1, 2):  # the pointer moves there, or GTK takes the place it was at; the button goes down, and up
            make = NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_  # noqa: E501
            NSApp.postEvent_atStart_(make(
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

        now = NSProcessInfo.processInfo().systemUptime()
        for number, letter in enumerate(text):
            for kind in (10, 11):  # the key goes down, and up
                key = NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_  # noqa: E501
                NSApp.postEvent_atStart_(key(  # GTK tells keys apart by the millisecond, so each has its own
                    kind, (0, 0), command << 20, now + number / 100,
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

    def page_has(script: str, wanted: str):
        end, found = time.monotonic() + 10, None
        while found != wanted:
            assert time.monotonic() < end, f"In the page, {script} is {found!r}, not {wanted!r}"
            yield 200
            found = yield from ask(view, script)

    def field_has(word: str):  # macOS may give it a capital letter
        yield from page_has("document.querySelector('input').value.toLowerCase()", word)

    middle = yield from ask(view, "const box = document.querySelector('input').getBoundingClientRect();"
                                  "`${box.x + box.width / 2} ${box.y + box.height / 2}`")
    x, y = map(float, middle.split())
    _found, page = view.compute_bounds(window)
    click(window, page.get_x() + x, page.get_y() + y)
    yield from page_has("document.activeElement.tagName", "INPUT")
    press_keys(window, "water")
    yield from field_has("water")
    press_keys(window, "a", command=True)
    field = "document.querySelector('input')"
    yield from page_has(f"`${{{field}.selectionStart}} ${{{field}.selectionEnd}}`", "0 5")
    press_keys(window, "seeds")
    yield from field_has("seeds")
    yield 700  # long enough for macOS to offer "Seeds" in a bubble. It would take the next click for itself
    if MAC:
        from AppKit import NSApp

        assert not any("Correction" in w.className() and w.isVisible() for w in NSApp.windows()), "A correction is offered"
    shoot("typed")

    box = window._composer._textview
    _found, area = box.compute_bounds(window)
    click(window, area.get_x() + area.get_width() / 2, area.get_y() + area.get_height() / 2)
    yield from wait_for("The cursor in the message box", box.has_focus)  # until then the page gets the words
    yield 500
    for word in ("tree", "grass"):  # the second replaces the first
        press_keys(window, word)
        yield from wait_for(f"{word!r} in the message box", lambda: window._composer.current_text() == word)
        press_keys(window, "a", command=True)
        yield from wait_for("The selection", box.get_buffer().get_has_selection)
    window._composer.set_text("")
    yield from field_has("seeds")
    window.activate_action("win.toggle-browser", None)


def notifies(window, _project, shoot):
    from gi.repository import Gio, GLib

    app = Gio.Application.get_default()
    app.show_notification("demo", "Claude finished", "Check the colours against contrast rules is ready for "
                          "your next message.", "focus-session", GLib.Variant("s", f"{OTHERS}3"))
    yield 2500
    if not MAC:  # a build machine does not disturb: Windows only lists what arrives
        os.startfile("ms-actioncenter:")
        yield 2500
    shoot("notification")
    if not MAC:
        from ctypes import windll

        from helios import windows

        os.startfile("ms-actioncenter:")
        assert not windll.user32.SendMessageW(windows._icon.window, windows._FROM_ICON, 0, 0x405)  # a click on it
        yield from wait_for("The session it is about", lambda: shows(window, "The dates were too light"))
    app.withdraw_notification("demo")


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


CHECKS = [shows_a_session, runs_an_agent, stops_an_agent, keeps_a_draft, starts_agents_clean, shows_a_page,
          lets_agents_use_the_page, previews_html_in_a_reply, says_what_it_is]
CHECKS += [turns_translucent, has_the_systems_sidebar, draws_every_part, runs_a_shell,
           fills_the_menu_bar] if MAC else []
ON_SCREEN = [takes_clicks_and_keys, notifies, picks_a_folder, signs_in_from_a_terminal,
             says_when_a_new_version_is_out]


def report_invalid_calls() -> None:
    """Say who asks Windows' C library for something it does not know (see helios/_windows.py)."""
    import ctypes

    kernel32 = ctypes.windll.kernel32

    @ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p)
    def report(*_details) -> None:
        frames = (ctypes.c_void_p * 20)()
        count = ctypes.windll.ntdll.RtlCaptureStackBackTrace(0, 20, frames, None)
        print("AN INVALID CALL TO C, from", flush=True)
        for address in frames[:count]:
            module, name = ctypes.c_void_p(), ctypes.create_unicode_buffer(260)
            kernel32.GetModuleHandleExW(6, ctypes.c_void_p(address), ctypes.byref(module))
            kernel32.GetModuleFileNameW(module, name, 260)
            print("  ", Path(name.value).name, hex(address - (module.value or 0)), flush=True)
        faulthandler.dump_traceback()

    globals()["_report"] = report  # ctypes does not keep it
    ctypes.cdll.ucrtbase._set_invalid_parameter_handler(report)


def run(project: Path, pictures: Path, check) -> None:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Gio, GLib

    from helios import log
    from helios.__main__ import main as launch
    from helios.backend import ui_state, updates

    faulthandler.enable()
    if not MAC:
        report_invalid_calls()
    log.setup()
    log.install_excepthook()
    ui_state.store().set("color_scheme", "dark")
    ui_state.store().set("model", MODEL)
    if check is says_when_a_new_version_is_out:
        github = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=stand_in_for_github, args=(github,), daemon=True).start()
        updates.LATEST = updates.DOWNLOADS = f"http://127.0.0.1:{github.getsockname()[1]}/"
    else:
        ui_state.store().set(updates.CHECKED_KEY, time.time())  # or each check would ask GitHub
    outcome: list[str] = []

    def failed(error: BaseException) -> None:
        outcome.append("failed")
        print(*traceback.format_exception(error), flush=True)

    previous_hook, sys.excepthook = sys.excepthook, lambda _kind, error, _tb: failed(error)

    def steps():
        from helios.main_window import MainWindow

        while not isinstance(window := Gio.Application.get_default().props.active_window, MainWindow):
            yield 100
        if MAC:
            from AppKit import NSApplication

            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        yield from wait_for("The conversation", lambda: shows(window, "Overdue"))
        yield from wait_for("The list of models", lambda: not shows(window, MODEL, window))
        yield 1500
        yield from check(window, project, lambda picture: photograph(window, pictures / f"{picture}.png"))
        outcome.append("passed")

    running = steps()

    def advance() -> bool:
        try:
            GLib.timeout_add(next(running), advance)
        except StopIteration:
            Gio.Application.get_default().activate_action("quit", None)
        except Exception as error:  # noqa: BLE001  any failure must end the run
            failed(error)
            photograph_screen(pictures / f"failed-{check.__name__}.png")
            Gio.Application.get_default().quit()
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(100, advance)
    sys.argv = ["helios"]
    status = launch()
    sys.excepthook = previous_hook
    sys.exit(status or outcome != ["passed"])


if __name__ == "__main__":
    main()
