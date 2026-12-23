"""Tests for classic core26 Snap packaging, runtime relocation and host-env isolation."""

from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
from pathlib import Path
from unittest import mock

import pytest

from helios.backend import browser_tools, checkpoints, estate_config, estate_setup
from helios.backend import git_changes, git_review
from helios.backend.process import env_scrub, snap_env

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_relocate_module():
    path = REPO_ROOT / "snap" / "local" / "relocate_classic_runtime.py"
    spec = importlib.util.spec_from_file_location("relocate_classic_runtime", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_snap_env(snap_dir: Path) -> dict[str, str]:
    env = {
        "HOME": "/tmp/fake-home",
        "USER": "tester",
        "SHELL": "/bin/zsh",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "SNAP": str(snap_dir),
        "SNAP_NAME": "helios",
        "SNAP_REVISION": "42",
        "SNAP_USER_DATA": "/tmp/fake-home/snap/helios/42",
        "HELIOS_SNAP_ACTIVE": "1",
        "LD_LIBRARY_PATH": f"{snap_dir}/usr/lib/x86_64-linux-gnu",
        "PYTHONPATH": f"{snap_dir}/usr/lib/python3/dist-packages",
        "PYTHONHOME": f"{snap_dir}/usr",
        "GI_TYPELIB_PATH": f"{snap_dir}/usr/lib/x86_64-linux-gnu/girepository-1.0",
        "XDG_DATA_DIRS": f"{snap_dir}/usr/share:/usr/local/share:/usr/share",
        "FONTCONFIG_FILE": f"{snap_dir}/etc/fonts/helios-snap-fonts.conf",
        "HELIOS_SNAP_ORIG_LD_LIBRARY_PATH": "/opt/host/lib",
        "HELIOS_SNAP_ORIG_PYTHONPATH": snap_env.UNSET_SENTINEL,
        "HELIOS_SNAP_ORIG_PYTHONHOME": snap_env.UNSET_SENTINEL,
        "HELIOS_SNAP_ORIG_PATH": "/usr/local/bin:/usr/bin:/bin",
        "HELIOS_SNAP_ORIG_GI_TYPELIB_PATH": snap_env.UNSET_SENTINEL,
        "HELIOS_SNAP_ORIG_XDG_DATA_DIRS": "/usr/local/share:/usr/share",
        "HELIOS_SNAP_ORIG_FONTCONFIG_FILE": snap_env.UNSET_SENTINEL,
        "ANTHROPIC_API_KEY": "sk-ant-test",
        "GITHUB_TOKEN": "ghp_should_drop",
        "DISPLAY": ":99",
    }
    return env


def test_is_helios_snap_requires_both_markers(tmp_path):
    assert not snap_env.is_helios_snap({})
    assert not snap_env.is_helios_snap({"SNAP": str(tmp_path)})
    assert not snap_env.is_helios_snap({"HELIOS_SNAP_ACTIVE": "1"})
    assert snap_env.is_helios_snap({"HELIOS_SNAP_ACTIVE": "1", "SNAP": str(tmp_path)})


def test_restore_host_env_noop_outside_snap():
    original = {
        "PATH": "/usr/bin:/bin",
        "SNAP": "/snap/some-terminal/current",
        "LD_LIBRARY_PATH": "/custom/lib",
    }
    assert snap_env.restore_host_env(original) == original


def test_restore_host_env_reverses_snap_mutations(tmp_path):
    env = _fake_snap_env(tmp_path)
    restored = snap_env.restore_host_env(env)
    assert restored["LD_LIBRARY_PATH"] == "/opt/host/lib"
    assert restored["XDG_DATA_DIRS"] == "/usr/local/share:/usr/share"
    assert restored["PATH"] == "/usr/local/bin:/usr/bin:/bin"
    assert restored["SHELL"] == "/bin/zsh"
    for unset_var in ("PYTHONPATH", "PYTHONHOME", "GI_TYPELIB_PATH", "FONTCONFIG_FILE"):
        assert unset_var not in restored
    for snap_var in ("SNAP", "SNAP_NAME", "SNAP_REVISION", "SNAP_USER_DATA", "HELIOS_SNAP_ACTIVE"):
        assert snap_var not in restored
    assert not any(k.startswith(snap_env.ORIG_ENV_PREFIX) for k in restored)


def test_scrubbed_child_env_restores_host_env_and_scrubs_secrets(tmp_path):
    env = _fake_snap_env(tmp_path)
    child = env_scrub.scrubbed_child_env(env, keep=env_scrub.CLAUDE_AUTH_ENV)
    assert child["XDG_DATA_DIRS"] == "/usr/local/share:/usr/share"
    assert child["PATH"] == "/usr/local/bin:/usr/bin:/bin"
    assert child["ANTHROPIC_API_KEY"] == "sk-ant-test"
    assert child["WAYLAND_DISPLAY"] == env_scrub.NO_DESKTOP_WAYLAND_DISPLAY
    assert "DISPLAY" not in child
    assert "GITHUB_TOKEN" not in child
    assert "SNAP" not in child
    assert "HELIOS_SNAP_ACTIVE" not in child
    assert "PYTHONPATH" not in child
    assert "PYTHONHOME" not in child
    assert "LD_LIBRARY_PATH" not in child  # _PAT credential marker also drops LD_LIBRARY_PATH


def test_import_workload_identity_runs_systemctl_with_host_env(monkeypatch, tmp_path):
    fake_env = _fake_snap_env(tmp_path)
    monkeypatch.setattr(os, "environ", fake_env.copy())
    captured: dict[str, object] = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(cmd, 0, stdout="INFISICAL_API_URL=https://example.invalid\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    target: dict[str, str] = {}
    adopted = env_scrub.import_workload_identity(target)
    assert adopted == ("INFISICAL_API_URL",)
    assert target["INFISICAL_API_URL"] == "https://example.invalid"
    sent_env = captured["env"]
    assert isinstance(sent_env, dict)
    assert sent_env["LD_LIBRARY_PATH"] == "/opt/host/lib"
    assert "SNAP" not in sent_env
    assert "HELIOS_SNAP_ACTIVE" not in sent_env


def test_git_and_estate_helpers_use_host_env(monkeypatch, tmp_path):
    fake_env = _fake_snap_env(tmp_path)
    monkeypatch.setattr(os, "environ", fake_env.copy())

    review_env = git_review._env()
    assert review_env["LD_LIBRARY_PATH"] == "/opt/host/lib"
    assert "SNAP" not in review_env
    assert review_env["GIT_TERMINAL_PROMPT"] == "0"

    cfg = estate_config.ServerConfig("demo", "/usr/bin/true", (), {"CUSTOM": "1"})
    estate_child = cfg.child_env()
    assert estate_child["PATH"] == "/usr/local/bin:/usr/bin:/bin"
    assert estate_child["CUSTOM"] == "1"
    assert "SNAP" not in estate_child

    seen_envs: list[dict[str, str]] = []

    def fake_run(cmd, **kwargs):
        seen_envs.append(kwargs["env"])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(checkpoints.subprocess, "run", fake_run)
    checkpoints._git(tmp_path, "status")
    assert seen_envs[-1]["LD_LIBRARY_PATH"] == "/opt/host/lib"
    assert "SNAP" not in seen_envs[-1]

    class _FakePopen:
        def __init__(self, cmd, **kwargs):
            seen_envs.append(kwargs["env"])
            raise OSError("stop")

    monkeypatch.setattr(git_changes.subprocess, "Popen", _FakePopen)
    with pytest.raises(git_changes.ChangesError):
        git_changes._git(str(tmp_path), "status")
    assert seen_envs[-1]["LD_LIBRARY_PATH"] == "/opt/host/lib"
    assert "SNAP" not in seen_envs[-1]


def test_packaged_helper_discovery_prefers_snap_when_not_in_checkout(monkeypatch, tmp_path):
    helpers = tmp_path / "usr" / "lib" / "helios"
    helpers.mkdir(parents=True)
    browser_bin = helpers / "helios-browser-mcp"
    estate_bin = helpers / "helios-estate-mcp"
    browser_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    estate_bin.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

    monkeypatch.setenv("HELIOS_SNAP_ACTIVE", "1")
    monkeypatch.setenv("SNAP", str(tmp_path))

    assert snap_env.packaged_helper("helios-browser-mcp") == browser_bin
    assert estate_setup._resolve_estate_script(tmp_path / "no-checkout") == estate_bin

    # Simulate an installed wheel outside the repository checkout.
    fake_module = tmp_path / "usr" / "lib" / "python3" / "dist-packages" / "helios" / "backend" / "browser_tools.py"
    fake_module.parent.mkdir(parents=True)
    fake_module.write_text("", encoding="utf-8")
    monkeypatch.setattr(browser_tools, "__file__", str(fake_module))
    assert browser_tools.launcher_path() == browser_bin


def test_helios_launcher_snapshots_and_round_trips_host_env(tmp_path):
    snap_dir = tmp_path / "snap-root"
    (snap_dir / "bin").mkdir(parents=True)
    (snap_dir / "usr" / "bin").mkdir(parents=True)
    (snap_dir / "etc" / "fonts").mkdir(parents=True)
    (snap_dir / "etc" / "ssl" / "certs").mkdir(parents=True)
    (snap_dir / "etc" / "fonts" / "helios-snap-fonts.conf").write_text("<fontconfig/>", encoding="utf-8")
    (snap_dir / "etc" / "ssl" / "certs" / "ca-certificates.crt").write_text("", encoding="utf-8")

    # Copy the real launcher into the fake snap tree.
    launcher = snap_dir / "bin" / "helios-launcher"
    launcher.write_text((REPO_ROOT / "snap" / "local" / "helios-launcher").read_text(encoding="utf-8"), encoding="utf-8")
    launcher.chmod(0o755)

    # Use a POSIX /bin/sh stub because PYTHONHOME points at the fake snap tree.
    fake_python = snap_dir / "usr" / "bin" / "python3"
    fake_python.write_text("#!/bin/sh\nexec /usr/bin/env\n", encoding="utf-8")
    fake_python.chmod(0o755)

    host_input = {
        "PATH": "/opt/user/bin:/usr/bin:/bin",
        "HOME": "/tmp/user-home",
        "LD_LIBRARY_PATH": "/opt/host/lib64",
        "XDG_DATA_DIRS": "/usr/local/share:/usr/share",
        "USER_CUSTOM": "keep-me",
    }
    proc = subprocess.run(
        [str(launcher)],
        capture_output=True,
        text=True,
        env=host_input,
        timeout=10,
        check=True,
    )
    launched = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)

    assert launched["HELIOS_SNAP_ACTIVE"] == "1"
    assert launched["SNAP"] == str(snap_dir)
    assert launched["PATH"] == "/opt/user/bin:/usr/bin:/bin"
    assert launched["PYTHONHOME"] == f"{snap_dir}/usr"
    assert launched["PYTHONPATH"] == f"{snap_dir}/usr/lib/python3/dist-packages"
    assert launched["HELIOS_SNAP_ORIG_LD_LIBRARY_PATH"] == "/opt/host/lib64"
    assert launched["HELIOS_SNAP_ORIG_PYTHONPATH"] == snap_env.UNSET_SENTINEL
    assert launched["HELIOS_SNAP_ORIG_PYTHONHOME"] == snap_env.UNSET_SENTINEL

    round_tripped = snap_env.restore_host_env(launched)
    for key, value in host_input.items():
        assert round_tripped[key] == value
    for unset_var in ("PYTHONPATH", "PYTHONHOME", "GI_TYPELIB_PATH", "FONTCONFIG_FILE"):
        assert unset_var not in round_tripped
    assert "HELIOS_SNAP_ACTIVE" not in round_tripped
    assert "SNAP" not in round_tripped


def test_relocate_classic_runtime_patches_webkit_glycin_pixbuf_and_fonts(tmp_path):
    relocate = _load_relocate_module()
    arch = "x86_64-linux-gnu"
    prime = tmp_path / "prime"

    webkit_dir = prime / "usr" / "lib" / arch / "webkitgtk-6.0"
    webkit_dir.mkdir(parents=True)
    (webkit_dir / "WebKitWebProcess").write_bytes(b"ELF")

    lib_real = prime / "usr" / "lib" / arch / "libwebkitgtk-6.0.so.4.9.9"
    orig_bytes = (
        b"HEADER"
        + f"/usr/lib/{arch}/webkitgtk-6.0\x00".encode("ascii")
        + b"MIDDLE"
        + f"/usr/lib/{arch}/webkitgtk-6.0/injected-bundle/\x00".encode("ascii")
        + b"FOOTER"
    )
    lib_real.write_bytes(orig_bytes)
    lib_link = prime / "usr" / "lib" / arch / "libwebkitgtk-6.0.so.4"
    lib_link.symlink_to(lib_real.name)

    glycin_conf = prime / "usr" / "share" / "glycin-loaders" / "2+" / "conf.d" / "glycin-svg.conf"
    glycin_conf.parent.mkdir(parents=True)
    glycin_conf.write_text(
        "[loader:image/svg+xml]\nExec=/usr/libexec/glycin-loaders/2+/glycin-svg\n",
        encoding="utf-8",
    )

    loaders_dir = prime / "usr" / "lib" / arch / "gdk-pixbuf-2.0" / "2.10.0" / "loaders"
    loaders_dir.mkdir(parents=True)
    fake_loader = loaders_dir / "libpixbufloader_svg.so"
    fake_loader.write_bytes(b"SO")

    fake_query = tmp_path / "gdk-pixbuf-query-loaders"
    fake_query.write_text(
        '#!/bin/sh\nfor f in "$@"; do printf \'"%s"\\n"svg" 6 "gdk-pixbuf" "SVG" "LGPL"\\n\' "$f"; done\n',
        encoding="utf-8",
    )
    fake_query.chmod(stat.S_IRWXU)

    fonts_in = prime / "etc" / "fonts" / "helios-snap-fonts.conf.in"
    fonts_in.parent.mkdir(parents=True)
    fonts_in.write_text("<fontconfig><dir>/snap/@SNAP_NAME@/current/usr/share/fonts</dir></fontconfig>\n", encoding="utf-8")

    summary = relocate.relocate_all(prime, "helios", arch, query_loaders=fake_query)

    patched_bytes = lib_real.read_bytes()
    assert len(patched_bytes) == len(orig_bytes)
    assert b"/snap/helios/current/lib/wk600000000000\x00" in patched_bytes
    assert b"/snap/helios/current/lib/wk600000000000/injected-bundle/\x00" in patched_bytes
    assert b"/usr/lib/x86_64-linux-gnu/webkitgtk-6.0\x00" not in patched_bytes

    symlink = prime / "lib" / "wk600000000000"
    assert symlink.is_symlink()
    assert (symlink / "WebKitWebProcess").is_file()

    assert "Exec=/snap/helios/current/usr/libexec/glycin-loaders/2+/glycin-svg" in glycin_conf.read_text(encoding="utf-8")

    cache = (loaders_dir.parent / "loaders.cache").read_text(encoding="utf-8")
    assert '"/snap/helios/current/usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader_svg.so"' in cache

    fonts_out = prime / "etc" / "fonts" / "helios-snap-fonts.conf"
    assert fonts_out.is_file() and not fonts_in.exists()
    assert "/snap/helios/current/usr/share/fonts" in fonts_out.read_text(encoding="utf-8")
    assert summary["webkit"]["exec_path"] == "/snap/helios/current/lib/wk600000000000"


def test_verify_elf_notes_mapped_detects_corrupted_pt_note(tmp_path):
    import struct

    relocate = _load_relocate_module()

    def build_elf(note_vaddr: int) -> Path:
        ehdr = bytearray(64)
        ehdr[0:6] = b"\x7fELF\x02\x01"
        struct.pack_into("<Q", ehdr, 32, 64)  # e_phoff
        struct.pack_into("<HH", ehdr, 54, 56, 2)  # e_phentsize, e_phnum
        ph_load = struct.pack("<IIQQQQQQ", 1, 4, 0, 0x0, 0x0, 0x1000, 0x1000, 0x1000)
        ph_note = struct.pack("<IIQQQQQQ", 4, 4, 0x200, note_vaddr, note_vaddr, 0x24, 0x24, 4)
        path = tmp_path / f"sample-{note_vaddr:x}.so"
        path.write_bytes(bytes(ehdr) + ph_load + ph_note)
        return path

    assert relocate.verify_elf_notes_mapped(build_elf(0x200)) == 1
    with pytest.raises(RuntimeError, match="Corrupted PT_NOTE"):
        relocate.verify_elf_notes_mapped(build_elf(0x9000))


def test_snapcraft_yaml_declares_classic_core26_invariants():
    text = (REPO_ROOT / "snap" / "snapcraft.yaml").read_text(encoding="utf-8")
    for required in (
        "name: helios",
        "base: core26",
        "adopt-info: helios",
        "grade: stable",
        "confinement: classic",
        "command: bin/helios-launcher",
        "enable-patchelf",
        "relocate_classic_runtime.py",
    ):
        assert required in text, f"Missing {required!r} in snap/snapcraft.yaml"


def test_gio_launcher_restores_host_env_and_scrubs_secrets(monkeypatch, tmp_path):
    gi = pytest.importorskip("gi")
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio

    fake_env = _fake_snap_env(tmp_path)
    # Use monkeypatch.setenv so C-level environ (read by Gio.SubprocessLauncher) updates too.
    for key, value in fake_env.items():
        monkeypatch.setenv(key, value)

    launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.STDOUT_PIPE)
    env_scrub.scrub_helios_env(launcher, keep=env_scrub.CLAUDE_AUTH_ENV)

    proc = launcher.spawnv(["/usr/bin/env"])
    ok, stdout_bytes, _ = proc.communicate_utf8(None, None)
    assert ok
    child = dict(line.split("=", 1) for line in stdout_bytes.splitlines() if "=" in line)
    assert child["XDG_DATA_DIRS"] == "/usr/local/share:/usr/share"
    assert child["ANTHROPIC_API_KEY"] == "sk-ant-test"
    assert child["WAYLAND_DISPLAY"] == env_scrub.NO_DESKTOP_WAYLAND_DISPLAY
    assert "SNAP" not in child
    assert "HELIOS_SNAP_ACTIVE" not in child
    assert "PYTHONPATH" not in child
    assert "GITHUB_TOKEN" not in child


def test_terminal_pane_passes_no_parent_envv_in_snap(monkeypatch, tmp_path):
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    gi.require_version("Vte", "3.91")
    from gi.repository import Gtk, Vte

    if not Gtk.init_check():
        pytest.skip("No GTK display available")

    from helios.widgets.terminal_pane import TerminalPane

    fake_env = _fake_snap_env(tmp_path)
    monkeypatch.setattr(os, "environ", fake_env | {"TERM": "xterm-kitty"})

    pane = TerminalPane(cwd=lambda: str(tmp_path))
    if not pane.available:
        pytest.skip("VTE unavailable")

    calls: list[tuple] = []

    def fake_spawn_async(self, pty_flags, cwd, argv, envv, spawn_flags, *rest):
        calls.append((cwd, argv, envv, spawn_flags))

    monkeypatch.setattr(Vte.Terminal, "spawn_async", fake_spawn_async)
    pane.new_tab(cwd=str(tmp_path))
    assert len(calls) == 1
    _cwd, argv, envv, spawn_flags = calls[0]
    assert argv[0] == "/bin/zsh"
    assert int(spawn_flags) & int(Vte.SPAWN_NO_PARENT_ENVV)
    env_map = dict(item.split("=", 1) for item in envv)
    assert env_map["LD_LIBRARY_PATH"] == "/opt/host/lib"
    assert "SNAP" not in env_map
    assert "HELIOS_SNAP_ACTIVE" not in env_map
    assert "TERM" not in env_map  # that of the terminal Helios was started from


def test_browser_engine_adds_snap_paths_to_webkit_sandbox(monkeypatch, tmp_path):
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk

    if not Gtk.init_check():
        pytest.skip("No GTK display available")

    from helios.widgets import browser_pane

    snap_dir = tmp_path / "helios-snap"
    snap_dir.mkdir()
    monkeypatch.setenv("HELIOS_SNAP_ACTIVE", "1")
    monkeypatch.setenv("SNAP", str(snap_dir))

    added: list[tuple[str, bool]] = []
    fake_context = mock.Mock()
    fake_context.add_path_to_sandbox.side_effect = lambda p, ro: added.append((p, ro))
    fake_webkit = mock.Mock()
    fake_webkit.WebContext.new.return_value = fake_context
    fake_webkit.NetworkSession.new.return_value = mock.Mock()
    monkeypatch.setattr(browser_pane, "_load_webkit", lambda: fake_webkit)

    engine = browser_pane._BrowserEngine()
    assert engine.context is fake_context
    assert (str(snap_dir), True) in added
