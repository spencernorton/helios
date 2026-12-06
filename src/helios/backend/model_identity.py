"""Decide whether two spellings of a model id name the same model.

Helios records the id the user picked. For Claude that is usually an alias
such as ``opus[1m]``; Claude Code then reports the id it resolved the alias
to (``claude-opus-5-5``) when the session starts. Comparing the strings
treats that report as a model switch, so every Claude-to-Claude switch was
recorded as two.

This module has no dependencies so the Work store can use it without
pulling in model discovery.
"""

from __future__ import annotations

import re

_PROVIDER_PREFIX_RE = re.compile(
    r"(?:anthropic|openai|google|muse|kimi|openrouter):", re.IGNORECASE
)
_CLAUDE_ALIAS_RE = re.compile(r"[a-z]{3,16}")
_CLAUDE_PINNED_RE = re.compile(r"claude-([a-z]{3,16})-\d[a-zA-Z0-9.-]*")


def _bare(model_id: str) -> str:
    m = (model_id or "").strip()
    prefix = _PROVIDER_PREFIX_RE.match(m)
    if prefix and m[prefix.end():].strip():
        m = m[prefix.end():].strip()
    return m.removesuffix("[1m]")


def _claude_family(model_id: str) -> tuple[str, bool]:
    """``(family, is_alias)`` for a Claude id, or ``("", False)``."""
    if _CLAUDE_ALIAS_RE.fullmatch(model_id):
        return model_id, True
    pinned = _CLAUDE_PINNED_RE.fullmatch(model_id)
    if pinned:
        return pinned.group(1), False
    return "", False


def reported_model_matches(recorded: str, reported: str) -> bool:
    """True when ``reported`` (what a CLI says it runs) is ``recorded``.

    An empty side matches anything, as before. The ``[1m]`` context suffix
    and a ``<provider>:`` prefix are ignored. A Claude alias matches any
    pinned id of its family, because the CLI resolves the alias to one.
    Two pinned ids, or two different aliases, must be equal: ``opus`` and
    ``sonnet`` differ, and so do ``claude-opus-4-8`` and ``claude-opus-5-5``.

    Use this only for a model a running CLI reported. An explicit switch
    from ``opus[1m]`` to an older pinned Opus is a real switch.
    """
    a = _bare(recorded)
    b = _bare(reported)
    if not a or not b or a == b:
        return True
    family_a, alias_a = _claude_family(a)
    family_b, alias_b = _claude_family(b)
    if not family_a or family_a != family_b:
        return False
    return alias_a != alias_b
