"""Cross-distro smoke test for the installed classic core26 Helios Snap.

Run under ``dbus-run-session -- xvfb-run -a`` on the host distribution after
``sudo snap install --dangerous --classic ./snap-dist/helios_*_amd64.snap``.
Exercises the real ``/snap/bin/helios`` entrypoint, GTK4 + Adw + WebKitGTK 6.0
+ VTE 3.91 initialization, bundled MCP helpers, WebKit document loading via the
relocated WebKitWebProcess, and host-environment restoration for child tools.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SNAP_BIN = Path("/snap/bin/helios")
SNAP_CURRENT = Path("/snap/helios/current")

_IN_SNAP_PROBE = r"""
import importlib.metadata
import importlib.resources
import json
import os
import subprocess
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GtkSource", "5")
gi.require_version("WebKit", "6.0")
gi.require_version("Vte", "3.91")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, GdkPixbuf, Gio, GLib, Gtk, GtkSource, Vte, WebKit

import helios
from helios.__main__ import main as launch
from helios.backend import browser_tools, estate_setup
from helios.backend.process import env_scrub, snap_env

snap_dir = Path(os.environ["SNAP"]).resolve()
pkg_path = Path(helios.__file__).resolve()
assert pkg_path.is_relative_to(snap_dir), f"Expected package inside {snap_dir}, got {pkg_path}"
assert helios.__version__ == importlib.metadata.version("helios")
assert snap_env.is_helios_snap(), "Expected HELIOS_SNAP_ACTIVE=1 and SNAP inside probe"

resources = importlib.resources.files("helios")
assert resources.joinpath("resources/style/helios.css").read_text().strip()
svg_icons = [p for p in resources.joinpath("resources/icons").iterdir() if p.name.endswith(".svg")]
assert svg_icons, "Missing bundled SVG icons"

# Verify gdk-pixbuf SVG loader resolves from the relocated snap cache.
pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(svg_icons[0]))
assert pixbuf.get_width() > 0 and pixbuf.get_height() > 0

# Verify bundled helper discovery resolves inside $SNAP.
assert browser_tools.launcher_path().resolve().is_relative_to(snap_dir)
assert estate_setup._resolve_estate_script(Path("/nonexistent")).resolve().is_relative_to(snap_dir)

# Verify host-environment restoration runs host git and host Python cleanly
# without leaking core26 LD_LIBRARY_PATH, PYTHONPATH, PYTHONHOME or SNAP vars.
clean = snap_env.host_env()
assert "SNAP" not in clean and "HELIOS_SNAP_ACTIVE" not in clean
assert "LD_LIBRARY_PATH" not in clean or str(snap_dir) not in clean["LD_LIBRARY_PATH"]
assert "PYTHONHOME" not in clean
assert "PYTHONPATH" not in clean or str(snap_dir) not in clean["PYTHONPATH"]

git_check = subprocess.run(
    ["git", "--version"], capture_output=True, text=True, timeout=10, env=clean
)
assert git_check.returncode == 0 and "git version" in git_check.stdout, git_check.stderr

host_py = subprocess.run(
    [
        "/usr/bin/python3",
        "-c",
        (
            "import os, sys; "
            "assert 'SNAP' not in os.environ; "
            "assert 'HELIOS_SNAP_ACTIVE' not in os.environ; "
            "assert 'PYTHONHOME' not in os.environ; "
            "print(sys.executable, sys.version_info[:2])"
        ),
    ],
    capture_output=True,
    text=True,
    timeout=10,
    env=clean,
)
assert host_py.returncode == 0, f"Host python check failed: {host_py.stderr}"

scrubbed = env_scrub.scrubbed_child_env()
assert "SNAP" not in scrubbed and "HELIOS_SNAP_ACTIVE" not in scrubbed
assert scrubbed.get("WAYLAND_DISPLAY") == env_scrub.NO_DESKTOP_WAYLAND_DISPLAY

# Exercise MainWindow + composer + relocated WebKitGTK 6.0 HTML load + About dialog.
fixture = Path(os.environ["HOME"]) / "snap-runtime.html"
fixture.write_text("<title>Snap Runtime Fixture</title><h1>Classic core26 WebKit loaded</h1>")

failures = []
completed = []
phase = []
browser = []

def fail(error):
    failures.append(str(error))
    app = Gio.Application.get_default()
    if app:
        app.quit()

def on_exception(_kind, value, _tb):
    fail(value)

prev_hook = sys.excepthook
sys.excepthook = on_exception

def inspect():
    try:
        app = Gio.Application.get_default()
        if app is None or app.props.active_window is None:
            return GLib.SOURCE_CONTINUE
        window = app.props.active_window
        if not window.get_mapped():
            return GLib.SOURCE_CONTINUE
        from helios.main_window import MainWindow
        assert isinstance(window, MainWindow), "MainWindow did not launch"
        if not phase:
            window._composer.set_text("Synthetic snap-package draft")
            assert window._composer.current_text() == "Synthetic snap-package draft"
            assert window._browser.available, "WebKit browser pane unavailable in Snap"
            assert window.activate_action("win.open-media", GLib.Variant.new_string(fixture.as_uri()))
            browser.append(window._browser.get_visible_child()._selected_view())
            assert window._browser_btn.get_active(), "The preview action did not reveal the browser"
            phase.append("browser")
            return GLib.SOURCE_CONTINUE
        if phase[-1] == "browser":
            if not browser[0].get_mapped() or browser[0].is_loading() or not browser[0].get_title():
                return GLib.SOURCE_CONTINUE
            assert browser[0].get_title() == "Snap Runtime Fixture", (
                f"Unexpected WebKit title: {browser[0].get_title()!r}"
            )
            app.activate_action("about", None)
            phase.append("about")
            return GLib.SOURCE_CONTINUE
        if phase[-1] == "closing-about":
            if window.get_visible_dialog() is not None:
                return GLib.SOURCE_CONTINUE
            completed.append(True)
            app.activate_action("quit", None)
            return GLib.SOURCE_REMOVE
        dialog = window.get_visible_dialog()
        assert isinstance(dialog, Adw.AboutDialog), "About dialog did not open"
        dialog.close()
        phase.append("closing-about")
        return GLib.SOURCE_CONTINUE
    except Exception as exc:
        fail(exc)
        return GLib.SOURCE_REMOVE

def expired():
    watchdog.clear()
    fail("Snap widget and WebKit smoke test timed out after 30 seconds")
    return GLib.SOURCE_REMOVE

GLib.timeout_add(100, inspect)
watchdog = [GLib.timeout_add_seconds(30, expired)]
try:
    status = launch()
finally:
    sys.excepthook = prev_hook
    if watchdog:
        GLib.source_remove(watchdog[0])

assert not failures, f"Snap probe failures: {failures}"
assert completed, "Snap probe did not finish all UI phases"
assert status == 0, f"Helios exited with status {status}"
print(json.dumps({
    "version": helios.__version__,
    "package": str(pkg_path),
    "gtk": f"{Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}",
    "adw": f"{Adw.get_major_version()}.{Adw.get_minor_version()}.{Adw.get_micro_version()}",
    "webkit": f"{WebKit.get_major_version()}.{WebKit.get_minor_version()}.{WebKit.get_micro_version()}",
    "vte": f"{Vte.get_major_version()}.{Vte.get_minor_version()}.{Vte.get_micro_version()}",
    "gtksource": f"{GtkSource.get_major_version()}.{GtkSource.get_minor_version()}",
    "host_python": host_py.stdout.strip(),
}))
"""


def _isolated_env(root: Path) -> dict[str, str]:
    env = os.environ.copy()
    for variable, suffix in (
        ("HOME", "home"),
        ("HELIOS_STATE_DIR", "state"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_CACHE_HOME", "cache"),
        ("CLAUDE_HOME", "claude"),
    ):
        location = root / suffix
        location.mkdir(exist_ok=True)
        env[variable] = str(location)
    env.setdefault("GSK_RENDERER", "cairo")
    return env


def _wait_for_dbus(
    env: dict[str, str],
    object_path: str,
    proc_handle: subprocess.Popen[str] | None = None,
    timeout: float = 25.0,
) -> str:
    deadline = time.monotonic() + timeout
    last_err = ""
    while time.monotonic() < deadline:
        if proc_handle is not None and proc_handle.poll() is not None:
            out, err = proc_handle.communicate(timeout=5)
            raise AssertionError(
                f"/snap/bin/helios exited early ({proc_handle.returncode}) "
                f"before registering {object_path}:\nstdout:\n{out}\nstderr:\n{err}"
            )
        proc = subprocess.run(
            [
                "gdbus",
                "introspect",
                "--session",
                "--dest",
                "dev.norvi.Helios",
                "--object-path",
                object_path,
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout
        last_err = proc.stderr.strip()
        time.sleep(0.25)
    raise AssertionError(
        f"Timed out waiting for D-Bus object {object_path} on dev.norvi.Helios: {last_err}"
    )


def _check_browser_mcp(env: dict[str, str], cwd: Path) -> None:
    bus = env.get("DBUS_SESSION_BUS_ADDRESS", "")
    assert bus, "DBUS_SESSION_BUS_ADDRESS is required for browser MCP smoke check"
    helper = SNAP_CURRENT / "usr" / "lib" / "helios" / "helios-browser-mcp"
    assert helper.is_file() and os.access(helper, os.X_OK), f"Missing {helper}"
    requests_payload = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        + "\n"
    )
    proc = subprocess.run(
        [str(helper), "--bus", bus, "--token", "smoke-test"],
        input=requests_payload,
        capture_output=True,
        text=True,
        cwd=str(cwd),
        env=env,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"helios-browser-mcp failed ({proc.returncode}): {proc.stderr}"
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 2, f"Expected 2 JSON-RPC replies, got {lines!r}"
    assert "result" in lines[0] and "serverInfo" in lines[0]["result"], lines[0]
    tools = lines[1]["result"]["tools"]
    assert any(tool["name"] == "browser_open" for tool in tools), tools


def _check_estate_mcp(cwd: Path) -> None:
    helper = SNAP_CURRENT / "usr" / "lib" / "helios" / "helios-estate-mcp"
    assert helper.is_file() and os.access(helper, os.X_OK), f"Missing {helper}"
    proc = subprocess.run(
        [str(helper), "--help"],
        capture_output=True,
        text=True,
        cwd=str(cwd),
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0 and proc.stdout.strip(), (
        f"helios-estate-mcp --help failed ({proc.returncode}): {proc.stderr}"
    )


def main() -> int:
    assert SNAP_BIN.exists() and os.access(SNAP_BIN, os.X_OK), f"Missing {SNAP_BIN}"
    snap_yaml = (SNAP_CURRENT / "meta" / "snap.yaml").read_text(encoding="utf-8")
    assert "base: core26" in snap_yaml, snap_yaml
    assert "confinement: classic" in snap_yaml, snap_yaml

    with tempfile.TemporaryDirectory(prefix="helios-snap-smoke-", dir=Path.home()) as tmp:
        root = Path(tmp)
        env = _isolated_env(root)

        # 1. Real /snap/bin/helios --help outside the repository checkout.
        help_proc = subprocess.run(
            [str(SNAP_BIN), "--help"],
            capture_output=True,
            text=True,
            cwd=str(root),
            env=env,
            timeout=20,
            check=False,
        )
        if help_proc.returncode < 0:
            diag_env = {**env, "PYTHONFAULTHANDLER": "1", "LD_DEBUG": "files"}
            diag = subprocess.run(
                [str(SNAP_BIN), "--help"],
                capture_output=True,
                text=True,
                cwd=str(root),
                env=diag_env,
                timeout=20,
                check=False,
            )
            tail = "\n".join(diag.stderr.splitlines()[-80:])
            raise AssertionError(
                f"/snap/bin/helios --help crashed with signal {-help_proc.returncode}:\n"
                f"stderr:\n{help_proc.stderr}\nLD_DEBUG/faulthandler tail:\n{tail}"
            )
        assert help_proc.returncode == 0 and help_proc.stdout.strip(), (
            f"/snap/bin/helios --help failed ({help_proc.returncode}): {help_proc.stderr}"
        )

        # 2. Launch real /snap/bin/helios, verify D-Bus + Browser interface + MCP helpers, then quit cleanly.
        app_proc = subprocess.Popen(
            [str(SNAP_BIN)],
            cwd=str(root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            _wait_for_dbus(env, "/dev/norvi/Helios", proc_handle=app_proc)
            _wait_for_dbus(env, "/dev/norvi/Helios/Browser", proc_handle=app_proc)
            _check_browser_mcp(env, root)
            _check_estate_mcp(root)
            quit_proc = subprocess.run(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "dev.norvi.Helios",
                    "--object-path",
                    "/dev/norvi/Helios",
                    "--method",
                    "org.gtk.Actions.Activate",
                    "quit",
                    "[]",
                    "{}",
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=10,
                check=False,
            )
            assert quit_proc.returncode == 0, f"D-Bus quit failed: {quit_proc.stderr}"
            stdout, stderr = app_proc.communicate(timeout=20)
        finally:
            if app_proc.poll() is None:
                app_proc.kill()
                app_proc.wait(timeout=5)

        log_path = Path(env["HELIOS_STATE_DIR"]) / "logs" / "helios.log"
        log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        assert app_proc.returncode == 0, (
            f"/snap/bin/helios exited {app_proc.returncode}\n"
            f"stdout:\n{stdout}\nstderr:\n{stderr}\nlog:\n{log_text}"
        )
        assert "Traceback (most recent call last):" not in log_text, log_text
        assert "Traceback (most recent call last):" not in stderr, stderr

        # 3. Run in-snap UI + WebKit document load + host-env isolation probe inside
        #    the exact launcher environment exported by bin/helios-launcher.
        probe_root = root / "probe"
        probe_root.mkdir()
        probe_env = _isolated_env(probe_root)
        probe_script = probe_root / "run_probe.py"
        probe_script.write_text(_IN_SNAP_PROBE, encoding="utf-8")

        launcher_text = (SNAP_CURRENT / "bin" / "helios-launcher").read_text(encoding="utf-8")
        marker = 'exec "$SNAP_ROOT/usr/bin/python3" -s -m helios "$@"'
        assert marker in launcher_text, "Unexpected bin/helios-launcher exec line"
        probe_launcher = probe_root / "probe-launcher.sh"
        probe_launcher.write_text(
            launcher_text.replace(
                marker,
                f'exec "$SNAP_ROOT/usr/bin/python3" -s "{probe_script}"',
                1,
            ),
            encoding="utf-8",
        )
        os.chmod(probe_launcher, 0o755)

        probe_proc = subprocess.run(
            ["snap", "run", "--shell", "helios"],
            input=f'exec "{probe_launcher}"\n',
            cwd=str(probe_root),
            env=probe_env,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        assert probe_proc.returncode == 0, (
            f"In-snap probe failed ({probe_proc.returncode}):\n"
            f"stdout:\n{probe_proc.stdout}\nstderr:\n{probe_proc.stderr}"
        )
        print("Snap smoke test passed:")
        print(probe_proc.stdout.strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
