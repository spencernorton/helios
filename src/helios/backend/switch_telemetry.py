"""Log what each model switch cost.

A switch used to leave no trace in ``helios.log``, so nobody could tell after
the fact how long one took or what the new model's first reply cost. Each
switch now writes two INFO lines:

* when it settles: the path taken (``live``, ``rebound``, ``resumed`` or
  ``fresh``), from and to, whether it worked, and how long it took;
* when the first reply after it lands: that turn's input, cache-write,
  cache-read and output tokens. A model's prompt cache is its own, so this
  reply re-reads the conversation; this line is what that cost.

Only model names and counts are logged, never prompt text.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from helios.log import get_logger

_log = get_logger(__name__)


@dataclass(slots=True)
class SwitchProbe:
    path: str
    from_label: str
    to_label: str
    started: float
    to_provider: str = ""
    # Set when the Work admits its next execution attempt. Only a result
    # after that can be the new model's reply; one that lands between the
    # switch and the next send belongs to the turn that was already running.
    armed: bool = False


def _label(provider: str, model: str) -> str:
    provider = str(provider or "").strip()
    model = str(model or "").strip()
    if provider and model:
        return f"{provider}:{model}"
    return model or provider or "?"


class SwitchTelemetry:
    """Pairs each switch with the first reply that follows it.

    Keys are the Work id when there is one, else a per-driver key: a staged
    switch has no driver yet, and the next turn on that Work is the first
    reply. A newer switch on the same key replaces an older unanswered one.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._awaiting: dict[str, SwitchProbe] = {}

    def begin(
        self,
        *,
        path: str,
        from_provider: str,
        from_model: str,
        to_provider: str,
        to_model: str,
        key: str = "",
    ) -> SwitchProbe:
        """Start timing a switch and, with ``key``, await its first reply.

        The probe is registered now, not when the switch settles: a live
        model change settles asynchronously, and the next send can be
        admitted (``arm``) before it does.
        """
        probe = SwitchProbe(
            path=path,
            from_label=_label(from_provider, from_model),
            to_label=_label(to_provider, to_model),
            started=self._clock(),
            to_provider=str(to_provider or "").strip(),
        )
        if key:
            self._awaiting[key] = probe
        return probe

    def settled(
        self,
        probe: SwitchProbe,
        *,
        key: str,
        ok: bool,
        detail: str = "",
        path: str = "",
    ) -> None:
        if path:
            probe.path = path
        elapsed_ms = max(0, int(round((self._clock() - probe.started) * 1000)))
        if ok:
            _log.info(
                "model switch %s -> %s via %s in %d ms",
                probe.from_label,
                probe.to_label,
                probe.path,
                elapsed_ms,
            )
            if key and key not in self._awaiting:
                self._awaiting[key] = probe
            return
        _log.info(
            "model switch %s -> %s via %s failed after %d ms%s",
            probe.from_label,
            probe.to_label,
            probe.path,
            elapsed_ms,
            f": {detail}" if detail else "",
        )
        if key and self._awaiting.get(key) is probe:
            del self._awaiting[key]

    def first_reply(
        self,
        keys: tuple[str, ...],
        result: dict[str, Any] | None,
        *,
        provider: str = "",
    ) -> None:
        """Log the first reply's usage for whichever key awaits one.

        A result before the next attempt was admitted (see ``arm``), or from
        another provider than the switch's target, leaves the probe waiting.
        """

        probe = None
        for key in keys:
            candidate = self._awaiting.get(key) if key else None
            if candidate is None:
                continue
            if not candidate.armed:
                return
            if candidate.to_provider and provider and candidate.to_provider != provider:
                return
            probe = self._awaiting.pop(key)
            break
        if probe is None:
            return
        usage: dict[str, Any] = {}
        if isinstance(result, dict):
            # A present turn_usage is authoritative even when empty: Gemini
            # sends {} when it cannot tell this turn from the session total
            # that ``usage`` then holds.
            turn_usage = result.get("turn_usage")
            if isinstance(turn_usage, dict):
                usage = turn_usage
            elif isinstance(result.get("usage"), dict):
                usage = result["usage"]
        if not usage:
            _log.info(
                "first reply after switch to %s (via %s): no usage reported",
                probe.to_label,
                probe.path,
            )
            return

        def count(name: str) -> int:
            try:
                return max(0, int(usage.get(name) or 0))
            except (TypeError, ValueError):
                return 0

        _log.info(
            "first reply after switch to %s (via %s): input %d, cache write %d, "
            "cache read %d, output %d tokens",
            probe.to_label,
            probe.path,
            count("input_tokens"),
            count("cache_creation_input_tokens"),
            count("cache_read_input_tokens"),
            count("output_tokens"),
        )

    def arm(self, keys: tuple[str, ...]) -> None:
        """The Work admitted a new execution attempt: its result is the reply."""

        for key in keys:
            probe = self._awaiting.get(key) if key else None
            if probe is not None:
                probe.armed = True

    def awaiting(self, key: str) -> bool:
        return key in self._awaiting


def telemetry_key(work_id: str, driver: Any) -> str:
    return f"work:{work_id}" if work_id else f"driver:{id(driver)}"


def for_window(window: Any) -> SwitchTelemetry:
    """The window's telemetry, created on first use (test stubs included)."""

    telemetry = getattr(window, "_helios_switch_telemetry", None)
    if not isinstance(telemetry, SwitchTelemetry):
        telemetry = SwitchTelemetry()
        try:
            window._helios_switch_telemetry = telemetry
        except AttributeError:
            pass
    return telemetry
