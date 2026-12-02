"""Sanctioned desktop OS navigation for agents (opt-in, GTK-widget-free).

All actions require:
1. User opt-in via Settings -> Tools -> Desktop OS navigation
   (``ui_state["os_agent_enabled"] == True``, default ``False``).
2. Per-session consent enforced by ``WindowBrowserMixin`` before execution.

Uses only documented, sanctioned Linux desktop interfaces:
- AT-SPI2 (``gi.repository.Atspi``) for window/widget discovery, stable ``a1``
  refs, semantic ``Action.do_action`` clicks, and ``EditableText`` entry.
- Sanctioned user-level input tools (``ydotool`` / ``xdotool``) when coordinate
  clicks or keystrokes are needed.
- Desktop launcher utilities (``gtk-launch`` / ``xdg-open``) to open apps.
- Standard screenshot tools (``grim`` / ``gnome-screenshot`` / ``import``).
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from helios.backend import ui_state
from helios.backend.process.env_scrub import scrubbed_child_env
from helios.log import get_logger

_log = get_logger("os_navigator")

_MAX_PNG_BYTES = 600_000
_INTERACTIVE_ROLES = frozenset({
    "push button",
    "toggle button",
    "radio button",
    "check box",
    "menu item",
    "check menu item",
    "radio menu item",
    "page tab",
    "link",
    "text",
    "password text",
    "entry",
    "combo box",
    "spin button",
    "slider",
    "list item",
    "tree item",
    "table cell",
    "icon",
})

_LOCK = threading.Lock()
_REFS: dict[str, dict[str, Any]] = {}
_ATSPI_LOADER: Callable[[], Any] | None = None


def register_atspi_loader(loader: Callable[[], Any] | None) -> None:
    """Register an optional AT-SPI2 module loader from the GTK layer."""
    global _ATSPI_LOADER
    _ATSPI_LOADER = loader


def is_enabled() -> bool:
    return bool(ui_state.store().get(ui_state.OS_AGENT_ENABLED_KEY, False))


def _load_atspi():
    loader = _ATSPI_LOADER
    if loader is None:
        return None
    try:
        return loader()
    except Exception:
        return None


def _input_backend() -> str:
    """Return the first available sanctioned pointer/keyboard CLI backend."""
    if shutil.which("ydotool"):
        # ydotool requires ydotoold socket accessible to the user.
        uid = os.getuid()
        for candidate in (
            os.environ.get("YDOTOOL_SOCKET", ""),
            f"/run/user/{uid}/.ydotool_socket",
            "/tmp/.ydotool_socket",
        ):
            if candidate and Path(candidate).is_socket():
                return "ydotool"
    if shutil.which("xdotool") and os.environ.get("DISPLAY"):
        return "xdotool"
    return ""


def _atspi_bounds(acc, atspi_mod) -> list[int] | None:
    try:
        comp = acc.get_component_iface()
        if comp is None:
            return None
        ext = comp.get_extents(atspi_mod.CoordType.SCREEN)
        if ext.width <= 0 or ext.height <= 0:
            return None
        return [int(ext.x), int(ext.y), int(ext.width), int(ext.height)]
    except Exception:
        return None


def list_windows() -> dict[str, Any]:
    atspi = _load_atspi()
    windows: list[dict[str, Any]] = []
    if atspi is not None:
        try:
            desktop = atspi.get_desktop(0)
            for i in range(desktop.get_child_count()):
                app = desktop.get_child_at_index(i)
                if app is None:
                    continue
                app_name = str(app.get_name() or "")
                for j in range(app.get_child_count()):
                    win = app.get_child_at_index(j)
                    if win is None:
                        continue
                    title = str(win.get_name() or "")
                    bounds = _atspi_bounds(win, atspi)
                    windows.append({
                        "app": app_name,
                        "title": title,
                        "role": str(win.get_role_name() or ""),
                        "bounds": bounds,
                    })
        except Exception as exc:
            _log.debug("AT-SPI window scan failed: %s", exc)
    return {
        "ok": True,
        "windows": windows,
        "atspi_available": atspi is not None,
        "input_backend": _input_backend() or "atspi-actions-only",
    }


def inspect_window(app: str = "", title: str = "", max_nodes: int = 120) -> dict[str, Any]:
    atspi = _load_atspi()
    if atspi is None:
        return {"ok": False, "error": "AT-SPI2 (gir1.2-atspi-2.0) is not available on this system."}
    app_needle = app.strip().lower()
    title_needle = title.strip().lower()
    cap = max(1, min(200, int(max_nodes)))

    elements: list[dict[str, Any]] = []
    new_refs: dict[str, dict[str, Any]] = {}
    matched_windows: list[dict[str, Any]] = []

    try:
        desktop = atspi.get_desktop(0)
        targets: list[tuple[str, str, Any]] = []
        for i in range(desktop.get_child_count()):
            a = desktop.get_child_at_index(i)
            if a is None:
                continue
            a_name = str(a.get_name() or "")
            if app_needle and app_needle not in a_name.lower():
                continue
            for j in range(a.get_child_count()):
                w = a.get_child_at_index(j)
                if w is None:
                    continue
                w_title = str(w.get_name() or "")
                if title_needle and title_needle not in w_title.lower():
                    continue
                targets.append((a_name, w_title, w))
                matched_windows.append({"app": a_name, "title": w_title, "bounds": _atspi_bounds(w, atspi)})
                if len(targets) >= 4:
                    break
            if len(targets) >= 4:
                break

        idx = 1
        for a_name, w_title, root in targets:
            stack: list[tuple[Any, int]] = [(root, 0)]
            visited = 0
            while stack and len(elements) < cap and visited < 2000:
                node, depth = stack.pop()
                visited += 1
                if node is None or depth > 14:
                    continue
                role = str(node.get_role_name() or "").lower()
                name = str(node.get_name() or "").strip()
                if role in _INTERACTIVE_ROLES:
                    bounds = _atspi_bounds(node, atspi)
                    if bounds is not None:
                        ref = f"a{idx}"
                        idx += 1
                        new_refs[ref] = {"node": node, "bounds": bounds, "name": name, "role": role, "app": a_name}
                        elements.append({
                            "ref": ref,
                            "app": a_name,
                            "window": w_title,
                            "role": role,
                            "name": name[:120],
                            "bounds": bounds,
                        })
                try:
                    n_children = min(node.get_child_count(), 120)
                    for k in range(n_children - 1, -1, -1):
                        child = node.get_child_at_index(k)
                        if child is not None:
                            stack.append((child, depth + 1))
                except Exception:
                    pass
    except Exception as exc:
        return {"ok": False, "error": f"Desktop inspection failed: {exc}"}

    with _LOCK:
        _REFS.clear()
        _REFS.update(new_refs)
    return {"ok": True, "windows": matched_windows, "elements": elements}


def _pointer_click(x: int, y: int, *, button: str = "left", double_click: bool = False) -> tuple[bool, str]:
    backend = _input_backend()
    child_env = scrubbed_child_env(desktop=True)
    if backend == "ydotool":
        btn_hex = {"left": "0xC0", "right": "0xC1", "middle": "0xC2"}.get(button, "0xC0")
        subprocess.run(["ydotool", "mousemove", "--absolute", "-x", str(x), "-y", str(y)], check=True, timeout=5, env=child_env)
        cmd = ["ydotool", "click"] + (["--repeat", "2"] if double_click else []) + [btn_hex]
        subprocess.run(cmd, check=True, timeout=5, env=child_env)
        return True, "ydotool"
    if backend == "xdotool":
        btn_num = {"left": "1", "middle": "2", "right": "3"}.get(button, "1")
        cmd = ["xdotool", "mousemove", "--sync", str(x), str(y), "click"]
        if double_click:
            cmd += ["--repeat", "2"]
        cmd.append(btn_num)
        subprocess.run(cmd, check=True, timeout=5, env=child_env)
        return True, "xdotool"
    return False, (
        "No screen-coordinate input daemon is active (start ydotoold for Wayland "
        "or use X11 xdotool, or target an element by AT-SPI ref from desktop_inspect)."
    )


def click(
    *,
    ref: str = "",
    x: int | None = None,
    y: int | None = None,
    button: str = "left",
    double_click: bool = False,
    on_phantom: Callable[[str, int, int, str], None] | None = None,
) -> dict[str, Any]:
    if ref:
        clean = ref.lstrip("@")
        with _LOCK:
            rec = _REFS.get(clean)
        if not rec:
            return {"ok": False, "error": f"Unknown or stale desktop ref {ref!r}; run desktop_inspect first."}
        bounds = rec["bounds"]
        cx = int(bounds[0] + bounds[2] / 2)
        cy = int(bounds[1] + bounds[3] / 2)
        if on_phantom is not None:
            on_phantom("Click", cx, cy, rec.get("name") or rec.get("role") or clean)
        # Prefer semantic AT-SPI Action.do_action(0) on Wayland/X11 when left-clicking.
        if button == "left" and not double_click:
            try:
                action = rec["node"].get_action_iface()
                if action is not None and action.get_n_actions() > 0:
                    if action.do_action(0):
                        return {"ok": True, "method": "atspi-action", "ref": clean, "name": rec.get("name", ""), "point": [cx, cy]}
            except Exception:
                pass
        ok, info = _pointer_click(cx, cy, button=button, double_click=double_click)
        if not ok:
            return {"ok": False, "error": info}
        return {"ok": True, "method": info, "ref": clean, "name": rec.get("name", ""), "point": [cx, cy]}

    if isinstance(x, int) and isinstance(y, int):
        if on_phantom is not None:
            on_phantom("Double-click" if double_click else "Click", x, y, f"({x}, {y})")
        ok, info = _pointer_click(x, y, button=button, double_click=double_click)
        if not ok:
            return {"ok": False, "error": info}
        return {"ok": True, "method": info, "point": [x, y]}

    return {"ok": False, "error": 'desktop_click needs "ref" (from desktop_inspect) or ("x", "y").'}


def type_or_key(
    *,
    ref: str = "",
    text: str = "",
    key: str = "",
    on_phantom: Callable[[str, int, int, str], None] | None = None,
) -> dict[str, Any]:
    if not text and not key:
        return {"ok": False, "error": 'desktop_type needs "text" or "key".'}
    if ref and text:
        clean = ref.lstrip("@")
        with _LOCK:
            rec = _REFS.get(clean)
        if not rec:
            return {"ok": False, "error": f"Unknown desktop ref {ref!r}; run desktop_inspect first."}
        bounds = rec["bounds"]
        cx = int(bounds[0] + bounds[2] / 2)
        cy = int(bounds[1] + bounds[3] / 2)
        if on_phantom is not None:
            on_phantom("Type", cx, cy, rec.get("name") or clean)
        try:
            comp = rec["node"].get_component_iface()
            if comp is not None:
                comp.grab_focus()
            editable = rec["node"].get_editable_text_iface()
            if editable is not None:
                editable.set_text_contents(text)
                return {"ok": True, "method": "atspi-editable-text", "ref": clean}
        except Exception:
            pass

    backend = _input_backend()
    child_env = scrubbed_child_env(desktop=True)
    if backend == "ydotool":
        if text:
            subprocess.run(["ydotool", "type", "--", text], check=True, timeout=8, env=child_env)
        if key:
            subprocess.run(["ydotool", "key", key], check=True, timeout=5, env=child_env)
        return {"ok": True, "method": "ydotool"}
    if backend == "xdotool":
        if text:
            subprocess.run(["xdotool", "type", "--clearmodifiers", "--", text], check=True, timeout=8, env=child_env)
        if key:
            subprocess.run(["xdotool", "key", "--clearmodifiers", key], check=True, timeout=5, env=child_env)
        return {"ok": True, "method": "xdotool"}
    return {"ok": False, "error": "No keyboard input backend active (start ydotoold or use X11 xdotool, or target an AT-SPI editable ref)."}


def open_app(app: str, url_or_path: str = "") -> dict[str, Any]:
    app = app.strip()
    if not app:
        return {"ok": False, "error": 'desktop_open_app needs "app".'}
    child_env = scrubbed_child_env(desktop=True)
    if url_or_path and shutil.which("xdg-open") and app.lower() in ("default", "browser", "open"):
        subprocess.Popen(["xdg-open", url_or_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=child_env)
        return {"ok": True, "launched": "xdg-open", "target": url_or_path}
    # Prefer matching installed .desktop IDs via gtk-launch.
    desktop_dirs = [
        Path.home() / ".local" / "share" / "applications",
        Path("/usr/local/share/applications"),
        Path("/usr/share/applications"),
        Path("/var/lib/snapd/desktop/applications"),
    ]
    needle = app.lower()
    matched_id = ""
    for d in desktop_dirs:
        if not d.is_dir():
            continue
        for entry in d.glob("*.desktop"):
            stem = entry.stem.lower()
            if stem == needle or needle == entry.name.lower():
                matched_id = entry.stem
                break
            if not matched_id and needle in stem:
                matched_id = entry.stem
        if matched_id == needle:
            break
    if matched_id and shutil.which("gtk-launch"):
        cmd = ["gtk-launch", matched_id] + ([url_or_path] if url_or_path else [])
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=child_env)
        return {"ok": True, "launched": matched_id, "method": "gtk-launch"}
    binary = shutil.which(app)
    if binary:
        cmd = [binary] + ([url_or_path] if url_or_path else [])
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=child_env)
        return {"ok": True, "launched": binary, "method": "binary"}
    return {"ok": False, "error": f"Could not find installed desktop application {app!r}."}


def capture_screenshot(region: list[int] | None = None) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        out = Path(tmp.name)
    child_env = scrubbed_child_env(desktop=True)
    try:
        captured = False
        if shutil.which("grim") and os.environ.get("WAYLAND_DISPLAY"):
            cmd = ["grim"]
            if region and len(region) == 4:
                cmd += ["-g", f"{region[0]},{region[1]} {region[2]}x{region[3]}"]
            cmd.append(str(out))
            res = subprocess.run(cmd, capture_output=True, timeout=8, env=child_env)
            captured = res.returncode == 0 and out.stat().st_size > 0
        if not captured and shutil.which("gnome-screenshot"):
            res = subprocess.run(["gnome-screenshot", "-f", str(out)], capture_output=True, timeout=8, env=child_env)
            captured = res.returncode == 0 and out.stat().st_size > 0
        if not captured and shutil.which("import") and os.environ.get("DISPLAY"):
            cmd = ["import", "-window", "root"]
            if region and len(region) == 4:
                cmd += ["-crop", f"{region[2]}x{region[3]}+{region[0]}+{region[1]}"]
            cmd.append(str(out))
            res = subprocess.run(cmd, capture_output=True, timeout=8, env=child_env)
            captured = res.returncode == 0 and out.stat().st_size > 0
        if not captured:
            return {"ok": False, "error": "No desktop screenshot tool succeeded (tried grim, gnome-screenshot, import)."}
        raw = out.read_bytes()
        return {"ok": True, "png_base64": base64.b64encode(raw).decode("ascii"), "bytes": len(raw)}
    finally:
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass


def handle_tool(
    tool: str,
    args: dict[str, Any],
    *,
    on_phantom: Callable[[str, int, int, str], None] | None = None,
) -> dict[str, Any]:
    if not is_enabled():
        return {
            "ok": False,
            "error": (
                "Desktop OS navigation is disabled. Enable Settings -> Tools -> "
                "Desktop OS navigation to let agents inspect and click native apps."
            ),
        }
    try:
        if tool == "desktop_windows":
            return list_windows()
        if tool == "desktop_inspect":
            return inspect_window(
                app=str(args.get("app") or ""),
                title=str(args.get("title") or ""),
                max_nodes=int(args.get("max_nodes") or 120),
            )
        if tool == "desktop_click":
            return click(
                ref=str(args.get("ref") or ""),
                x=args.get("x") if isinstance(args.get("x"), int) else None,
                y=args.get("y") if isinstance(args.get("y"), int) else None,
                button=str(args.get("button") or "left"),
                double_click=bool(args.get("double_click")),
                on_phantom=on_phantom,
            )
        if tool == "desktop_type":
            return type_or_key(
                ref=str(args.get("ref") or ""),
                text=str(args.get("text") or ""),
                key=str(args.get("key") or ""),
                on_phantom=on_phantom,
            )
        if tool == "desktop_open_app":
            return open_app(
                app=str(args.get("app") or ""),
                url_or_path=str(args.get("url_or_path") or ""),
            )
        if tool == "desktop_screenshot":
            reg = args.get("region")
            region = [int(v) for v in reg] if isinstance(reg, list) and len(reg) == 4 else None
            return capture_screenshot(region=region)
        return {"ok": False, "error": f"Unknown desktop tool: {tool}"}
    except Exception as exc:
        _log.debug("desktop tool %s failed: %s", tool, exc)
        return {"ok": False, "error": str(exc)}
