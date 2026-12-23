"""Host-environment restoration and runtime helpers for the classic Snap package.

When Helios runs from its classic ``core26`` Snap, ``bin/helios-launcher``
points Python, GTK4, libadwaita, WebKitGTK and Fontconfig at the bundled
``core26`` runtime inside ``$SNAP`` and snapshots each modified variable under
``HELIOS_SNAP_ORIG_<VAR>`` (or ``__HELIOS_SNAP_UNSET__`` when the host left it
unset).

Any subprocess Helios spawns for the user — coding-agent CLIs, MCP servers,
``git``, ``systemctl``, and interactive VTE shells — runs host binaries linked
against the host distribution's libraries, not the Snap's ``core26`` libraries.
Leaking ``LD_LIBRARY_PATH``, ``PYTHONPATH``, ``PYTHONHOME`` or ``GI_TYPELIB_PATH``
into those children breaks host tools on other distributions.

Activation is explicitly gated on ``HELIOS_SNAP_ACTIVE=1`` *and* a non-empty
``SNAP`` so a non-Snap Helios launched from inside a snapped terminal is never
mistaken for the Helios Snap.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

ACTIVE_ENV = "HELIOS_SNAP_ACTIVE"
ORIG_ENV_PREFIX = "HELIOS_SNAP_ORIG_"
UNSET_SENTINEL = "__HELIOS_SNAP_UNSET__"

# Runtime variables mutated by ``snap/local/helios-launcher``. Must stay in
# lockstep with the launcher's ``save_orig`` list.
SNAP_MANAGED_VARS = (
    "LD_LIBRARY_PATH",
    "PYTHONPATH",
    "PYTHONHOME",
    "PATH",
    "GI_TYPELIB_PATH",
    "GSETTINGS_SCHEMA_DIR",
    "GIO_MODULE_DIR",
    "GDK_PIXBUF_MODULE_FILE",
    "GDK_PIXBUF_MODULEDIR",
    "FONTCONFIG_PATH",
    "FONTCONFIG_FILE",
    "XDG_DATA_DIRS",
    "XDG_CONFIG_DIRS",
    "WEBKIT_INJECTED_BUNDLE_PATH",
    "GTK_PATH",
    "GTK_EXE_PREFIX",
    "GTK_DATA_PREFIX",
    "GST_PLUGIN_SYSTEM_PATH_1_0",
    "GST_PLUGIN_SCANNER",
    "GCONV_PATH",
    "LOCPATH",
    "LIBGL_DRIVERS_PATH",
    "__EGL_VENDOR_LIBRARY_DIRS",
    "GBM_BACKENDS_PATH",
    "DRIRC_CONFIGDIR",
    "VK_DRIVER_FILES",
    "VK_ICD_FILENAMES",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)

# Snap-injected markers removed from host child processes so host tools do not
# think they are executing inside Helios's snap context.
SNAP_RUNTIME_ENV = (
    ACTIVE_ENV,
    "SNAP",
    "SNAP_ARCH",
    "SNAP_COMMON",
    "SNAP_CONTEXT",
    "SNAP_COOKIE",
    "SNAP_DATA",
    "SNAP_EUID",
    "SNAP_INSTANCE_KEY",
    "SNAP_INSTANCE_NAME",
    "SNAP_LIBRARY_PATH",
    "SNAP_NAME",
    "SNAP_REAL_HOME",
    "SNAP_REEXEC",
    "SNAP_REVISION",
    "SNAP_UID",
    "SNAP_USER_COMMON",
    "SNAP_USER_DATA",
    "SNAP_VERSION",
)


def is_helios_snap(env: Mapping[str, str] | None = None) -> bool:
    """True only when running inside the packaged Helios Snap launcher."""
    source = os.environ if env is None else env
    return source.get(ACTIVE_ENV) == "1" and bool(source.get("SNAP"))


def snap_root(env: Mapping[str, str] | None = None) -> Path | None:
    """Return ``Path($SNAP)`` when inside the Helios Snap, else ``None``."""
    source = os.environ if env is None else env
    if not is_helios_snap(source):
        return None
    return Path(source["SNAP"])


def packaged_helper(name: str, env: Mapping[str, str] | None = None) -> Path | None:
    """Resolve an executable helper bundled under ``$SNAP/usr/lib/helios``."""
    root = snap_root(env)
    if root is not None:
        candidate = root / "usr" / "lib" / "helios" / name
    elif bundle := getattr(sys, "_MEIPASS", ""):
        candidate = Path(bundle) / name  # the Mac and Windows apps
    else:
        return None
    return candidate if candidate.is_file() else None


def restore_host_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a copy of ``env`` with Snap-injected runtime mutations reversed.

    Outside the Helios Snap this returns ``dict(env)`` unchanged.
    """
    source = os.environ if env is None else env
    restored = dict(source)
    if not is_helios_snap(source):
        return _without_bundle(restored)

    snap_prefix = source["SNAP"]
    for var in SNAP_MANAGED_VARS:
        orig_key = f"{ORIG_ENV_PREFIX}{var}"
        if orig_key in source:
            orig_val = source[orig_key]
            if orig_val == UNSET_SENTINEL:
                restored.pop(var, None)
            else:
                restored[var] = orig_val
        elif var != "PATH" and snap_prefix in restored.get(var, ""):
            restored.pop(var, None)

    for key in list(restored):
        if key.startswith(ORIG_ENV_PREFIX):
            restored.pop(key, None)
    for key in SNAP_RUNTIME_ENV:
        restored.pop(key, None)

    return restored


def _without_bundle(env: dict[str, str]) -> dict[str, str]:
    """The Mac and Windows apps point GTK at the files they carry. A program
    that Helios starts must not look for its own there."""
    bundle = getattr(sys, "_MEIPASS", "")
    if bundle:
        env.pop("GDK_PIXBUF_MODULE_FILE", None)  # on the Mac, a temporary copy
    for name, value in list(env.items()):
        if bundle and bundle in value:
            kept = [part for part in value.split(os.pathsep) if part and not part.startswith(bundle)]
            env.pop(name)
            if kept:
                env[name] = os.pathsep.join(kept)
    return env


def host_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Host environment suitable for spawning external host tools."""
    return restore_host_env(env)


def apply_host_env_to_gio_launcher(
    launcher, env: Mapping[str, str] | None = None
) -> None:
    """Apply :func:`restore_host_env` to a ``Gio.SubprocessLauncher``.

    No-op where Helios runs on the system's own libraries.
    """
    source = os.environ if env is None else env
    restored = restore_host_env(source)
    for key in sorted(set(source) - set(restored)):
        launcher.unsetenv(key)
    for key, value in restored.items():
        if source.get(key) != value:
            launcher.setenv(key, value, True)


def webkit_sandbox_paths(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Read-only runtime trees WebKit's bubblewrap sandbox needs in classic Snap."""
    root = snap_root(env)
    if root is None:
        return ()
    candidates = [root]
    try:
        candidates.append(root.resolve())
    except OSError:
        pass
    core26 = Path("/snap/core26/current")
    if core26.exists():
        candidates.append(core26)
        try:
            candidates.append(core26.resolve())
        except OSError:
            pass

    seen: set[str] = set()
    ordered: list[str] = []
    for path in candidates:
        text = str(path)
        if text not in seen and path.exists():
            seen.add(text)
            ordered.append(text)
    return tuple(ordered)
