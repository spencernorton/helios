"""Trusted local playtest slot registry and safe launch planner, GTK-free.

Agents can push interactive builds (for example native Unity HDRP players,
desktop prototypes, or game revisions) into a registered playtest slot under
``<state_dir>/playtest/<slot>.json`` and emit a ``helios-playtest`` card in
chat. Chat messages can only reference safe slug identifiers (slot, revision,
target) — never arbitrary shell commands — and Helios validates the manifest's
launcher binary plus first-time user trust before executing anything.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from helios import paths
from helios.backend import ui_state

PLAYTEST_ALLOWED_SLOTS_KEY = "playtest_allowed_slots"

_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_VALID_ACTIONS = frozenset({"launch", "remote", "stop"})


class PlaytestError(ValueError):
    """A playtest slot, revision, or launcher failed validation."""


@dataclass(frozen=True, slots=True)
class PlaytestTarget:
    id: str
    label: str


@dataclass(frozen=True, slots=True)
class PlaytestRevision:
    id: str
    label: str
    summary: str = ""
    built_at: str = ""
    build_dir: str = ""
    content_dir: str = ""
    default_target: str = ""
    targets: tuple[PlaytestTarget, ...] = ()
    preview_image: str = ""
    controls_hint: str = ""
    git_sha: str = ""
    compare_default: str = ""


@dataclass(frozen=True, slots=True)
class PlaytestSlot:
    slot: str
    title: str
    launcher: str
    project_cwd: str = ""
    current: str = ""
    pid_file: str = ""
    supports_remote: bool = False
    revisions: dict[str, PlaytestRevision] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PlaytestLaunchPlan:
    slot: str
    slot_title: str
    action: str
    revision_id: str
    revision_label: str
    target_id: str
    target_label: str
    launcher: str
    argv: tuple[str, ...]
    cwd: str
    trust_key: str


def is_valid_slug(value: str) -> bool:
    return bool(value and _SLUG_RE.fullmatch(value))


def playtest_dir() -> Path:
    return paths.state_dir() / "playtest"


def manifest_path(slot: str) -> Path | None:
    if not is_valid_slug(slot):
        return None
    return playtest_dir() / f"{slot}.json"


def _str(val: Any) -> str:
    return val.strip() if isinstance(val, str) else ""


def _parse_targets(raw: Any) -> tuple[PlaytestTarget, ...]:
    if not isinstance(raw, list):
        return ()
    out: list[PlaytestTarget] = []
    seen: set[str] = set()
    for entry in raw[:32]:
        if isinstance(entry, str) and is_valid_slug(entry.strip()):
            tid = entry.strip()
            if tid not in seen:
                seen.add(tid)
                out.append(PlaytestTarget(id=tid, label=tid))
        elif isinstance(entry, dict):
            tid = _str(entry.get("id"))
            if is_valid_slug(tid) and tid not in seen:
                seen.add(tid)
                out.append(PlaytestTarget(id=tid, label=_str(entry.get("label") or entry.get("name")) or tid))
    return tuple(out)


def load_slot(slot: str) -> PlaytestSlot | None:
    """Read and validate ``<state_dir>/playtest/<slot>.json``, or return ``None``."""
    path = manifest_path(slot)
    if path is None or not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    launcher = _str(raw.get("launcher"))
    if not launcher:
        return None
    revisions: dict[str, PlaytestRevision] = {}
    raw_revs = raw.get("revisions")
    if isinstance(raw_revs, dict):
        for rid, entry in raw_revs.items():
            if not is_valid_slug(str(rid)) or not isinstance(entry, dict):
                continue
            targets = _parse_targets(entry.get("targets"))
            default_target = _str(entry.get("default_target"))
            if default_target and not is_valid_slug(default_target):
                default_target = ""
            revisions[str(rid)] = PlaytestRevision(
                id=str(rid),
                label=_str(entry.get("label") or entry.get("name")) or str(rid),
                summary=_str(entry.get("summary") or entry.get("description")),
                built_at=_str(entry.get("built_at")),
                build_dir=_str(entry.get("build_dir")),
                content_dir=_str(entry.get("content_dir")),
                default_target=default_target or (targets[0].id if targets else ""),
                targets=targets,
                preview_image=_str(entry.get("preview_image") or entry.get("image")),
                controls_hint=_str(entry.get("controls_hint")),
                git_sha=_str(entry.get("git_sha")),
                compare_default=_str(entry.get("compare_default") or entry.get("compare")),
            )
    current = _str(raw.get("current"))
    if current and current not in revisions:
        current = ""
    if not current and revisions:
        current = next(iter(revisions))
    return PlaytestSlot(
        slot=slot,
        title=_str(raw.get("title")) or slot,
        launcher=launcher,
        project_cwd=_str(raw.get("project_cwd")),
        current=current,
        pid_file=_str(raw.get("pid_file")),
        supports_remote=bool(raw.get("supports_remote")),
        revisions=revisions,
    )


def _validate_launcher(launcher: str) -> str:
    p = Path(launcher).expanduser()
    if not p.is_absolute():
        raise PlaytestError("Playtest launcher must be an absolute path.")
    try:
        real = os.path.realpath(p)
        st = os.stat(real)
    except OSError as exc:
        raise PlaytestError(f"Playtest launcher not found: {launcher}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise PlaytestError(f"Playtest launcher is not a regular file: {real}")
    if not os.access(real, os.X_OK):
        raise PlaytestError(f"Playtest launcher is not executable: {real}")
    if st.st_mode & stat.S_IWOTH:
        raise PlaytestError(f"Refusing world-writable playtest launcher: {real}")
    return real


def resolve_launch(
    slot_name: str,
    *,
    revision: str = "",
    target: str = "",
    action: str = "launch",
) -> PlaytestLaunchPlan:
    """Validate slot, revision, target, and launcher and return a safe argv plan."""
    if not is_valid_slug(slot_name):
        raise PlaytestError(f"Invalid playtest slot name: {slot_name!r}")
    norm_action = (action or "launch").strip().lower()
    if norm_action not in _VALID_ACTIONS:
        raise PlaytestError(f"Unsupported playtest action: {action!r}")
    slot = load_slot(slot_name)
    if slot is None:
        raise PlaytestError(f"Playtest slot '{slot_name}' is not staged on this machine.")
    launcher_real = _validate_launcher(slot.launcher)
    trust_key = f"{slot.slot}:{launcher_real}"

    if norm_action == "stop":
        cwd = slot.project_cwd if slot.project_cwd and os.path.isdir(slot.project_cwd) else str(Path.home())
        return PlaytestLaunchPlan(
            slot=slot.slot,
            slot_title=slot.title,
            action="stop",
            revision_id="",
            revision_label="",
            target_id="",
            target_label="",
            launcher=launcher_real,
            argv=(launcher_real, "stop", "--slot", slot.slot),
            cwd=cwd,
            trust_key=trust_key,
        )

    rev_id = (revision or "").strip() or slot.current
    if not rev_id or not is_valid_slug(rev_id):
        raise PlaytestError(f"Playtest slot '{slot.slot}' has no valid staged revision.")
    rev = slot.revisions.get(rev_id)
    if rev is None:
        raise PlaytestError(f"Revision '{rev_id}' is not staged in slot '{slot.slot}'.")
    if rev.build_dir and not os.path.isdir(rev.build_dir):
        raise PlaytestError(f"Staged build folder is missing: {rev.build_dir}")

    target_id = (target or "").strip() or rev.default_target
    target_label = ""
    if target_id:
        if not is_valid_slug(target_id):
            raise PlaytestError(f"Invalid playtest target: {target_id!r}")
        if rev.targets:
            matched = next((t for t in rev.targets if t.id == target_id), None)
            if matched is None:
                raise PlaytestError(f"Target '{target_id}' is not available in revision '{rev_id}'.")
            target_label = matched.label
        else:
            target_label = target_id

    argv: list[str] = [launcher_real, "launch", "--slot", slot.slot, "--revision", rev.id]
    if target_id:
        argv.extend(["--target", target_id])
    if norm_action == "remote":
        argv.append("--remote")

    cwd = rev.build_dir if rev.build_dir and os.path.isdir(rev.build_dir) else (
        slot.project_cwd if slot.project_cwd and os.path.isdir(slot.project_cwd) else str(Path.home())
    )
    return PlaytestLaunchPlan(
        slot=slot.slot,
        slot_title=slot.title,
        action=norm_action,
        revision_id=rev.id,
        revision_label=rev.label,
        target_id=target_id,
        target_label=target_label,
        launcher=launcher_real,
        argv=tuple(argv),
        cwd=cwd,
        trust_key=trust_key,
    )


def active_run_info(slot: PlaytestSlot) -> dict[str, Any] | None:
    """Return running state dict if the slot's tracked PID is still alive, else ``None``."""
    if not slot.pid_file:
        return None
    p = Path(slot.pid_file).expanduser()
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    if not isinstance(pid, int) or pid <= 1:
        return None
    stat_path = Path(f"/proc/{pid}/stat")
    try:
        stat_text = stat_path.read_text(encoding="utf-8", errors="ignore")
        # Field 22 (index 19 after ')') is process start time in clock ticks.
        after_comm = stat_text.rsplit(")", 1)[1].split()
        ticks = int(after_comm[19])
    except (OSError, IndexError, ValueError):
        return None
    expected_ticks = data.get("start_ticks")
    if isinstance(expected_ticks, int) and expected_ticks > 0 and ticks != expected_ticks:
        return None
    return data


def allowed_slots() -> set[str]:
    return set(ui_state.store().get(PLAYTEST_ALLOWED_SLOTS_KEY, []) or [])


def is_slot_allowed(trust_key: str) -> bool:
    return bool(trust_key) and trust_key in allowed_slots()


def allow_slot(trust_key: str) -> None:
    if trust_key:
        ui_state.store().set(PLAYTEST_ALLOWED_SLOTS_KEY, sorted(allowed_slots() | {trust_key}))
