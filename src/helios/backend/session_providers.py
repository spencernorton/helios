"""Resolve which backend produced a given session without guessing.

Claude sessions are self-describing (the `claude` CLI writes its own project
JSONLs), but they're all Anthropic. Codex/GPT sessions are mirrored to disk by
Helios itself (see [process.codex_transcript]); to know a session's provider
without re-reading every transcript on every sidebar render, we keep a tiny
side index: session_id -> provider.

The index is consulted in two places:
  * the sidebar, to render the per-row GPT/Claude chip;
  * MainWindow, to route a resume to the right driver (Codex vs claude).

A missing entry means *unknown*.  Passing an opaque native id to the wrong CLI
can create a new conversation while presenting it as a resume, so routing
callers must require positive, non-conflicting evidence. JSON under
``~/.helios/`` is owner-only, mirroring [project_names] / [ui_state].
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO

from helios.backend import model_catalog
from helios.log import get_logger
from helios.paths import state_dir

_lock = threading.Lock()
_cache: dict[str, str] | None = None
_cache_malformed = False
_log = get_logger("session-providers")
_KNOWN_PROVIDERS = frozenset(
    {
        model_catalog.PROVIDER_ANTHROPIC,
        model_catalog.PROVIDER_OPENAI,
        model_catalog.PROVIDER_GOOGLE,
        model_catalog.PROVIDER_MUSE,
        model_catalog.PROVIDER_KIMI,
        model_catalog.PROVIDER_OPENROUTER,
    }
)
# The version marker in the chats that Helios itself writes for a provider.
MIRROR_PROVIDERS = {
    "helios-codex": model_catalog.PROVIDER_OPENAI,
    "helios-openrouter": model_catalog.PROVIDER_OPENROUTER,
    "helios-gemini": model_catalog.PROVIDER_GOOGLE,
    "helios-muse": model_catalog.PROVIDER_MUSE,
    "helios-kimi": model_catalog.PROVIDER_KIMI,
}
_CLAUDE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
_LAST_BYTES = 1024

#: What reading the chats found, by path and session, from this run and earlier
#: ones. Reading gigabytes of chats again kept every start busy for seconds.
_found: dict[tuple[str, str], tuple] | None = None
_found_lock = threading.Lock()
_unsaved = 0  # bytes read since it was last saved
_SAVE_AFTER = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ProviderResolution:
    """Provider evidence for one transcript/native conversation."""

    provider: str = ""
    sources: tuple[str, ...] = ()
    conflicted: bool = False

    @property
    def known(self) -> bool:
        return self.provider in _KNOWN_PROVIDERS and not self.conflicted


def _path() -> Path:
    """Resolve the provider-index path at call time.

    Reading ``state_dir()`` on every call means that changing
    ``HELIOS_STATE_DIR`` (e.g. between test fixtures) is automatically
    respected without needing to patch a module-level constant.
    """
    return state_dir() / "session-providers.json"


def _load() -> dict[str, str]:
    global _cache, _cache_malformed
    if _cache is not None:
        return _cache
    p = _path()
    if not p.is_file():
        _cache = {}
        _cache_malformed = False
        return _cache
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _cache = {}
        _cache_malformed = True
        return _cache
    if not isinstance(data, dict):
        _cache = {}
        _cache_malformed = True
        return _cache
    _cache_malformed = False
    _cache = {
        str(k): (v if isinstance(v, str) else "__invalid_provider_value__")
        for k, v in data.items()
    }
    return _cache


def _save(data: dict[str, str]) -> bool:
    return _write(_path(), json.dumps(data, indent=2, sort_keys=True))


def _write(p: Path, text: str) -> bool:
    # See project_names._save for the 0700/0600 rationale.
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(p.parent, 0o700)
        except OSError:
            pass
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(p)
        return True
    except OSError as e:
        _log.warning("could not save %s: %s", p.name, e)
        return False


def _provider_of_version(version: object) -> str:
    if not isinstance(version, str):
        return ""
    if version in MIRROR_PROVIDERS:
        return MIRROR_PROVIDERS[version]
    if _CLAUDE_VERSION_RE.fullmatch(version.strip()):
        return model_catalog.PROVIDER_ANTHROPIC
    return ""


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _found_by_now() -> dict[tuple[str, str], tuple]:
    """Call it with the lock. Anything odd in the file means: read the chats again."""
    global _found
    if _found is None:
        _found = {}
        try:
            saved = json.loads((state_dir() / "transcript-evidence.json").read_text(encoding="utf-8"))
            if saved["markers"] == sorted(MIRROR_PROVIDERS):
                _found = {
                    (str(path), str(session_id)): (
                        tuple(map(int, seen)), int(offset), (int(length), str(digest)),
                        sorted(_KNOWN_PROVIDERS.intersection(owners)), str(conflict),
                    )
                    for path, session_id, seen, offset, (length, digest), owners, conflict in saved["chats"]
                    if len(seen) == 4
                }
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return _found


def save_evidence() -> None:
    """Keep what reading the chats found, once that was enough to be worth it.
    The next start then reads only what they gained."""
    global _unsaved
    with _found_lock:
        if _unsaved < _SAVE_AFTER:
            return
        _unsaved = 0
        found = _found_by_now()
        for key in [key for key in found if not os.path.exists(key[0])]:
            del found[key]
        chats = [[*key, *state] for key, state in found.items()]
    _write(state_dir() / "transcript-evidence.json", json.dumps({"markers": sorted(MIRROR_PROVIDERS), "chats": chats}))


class _TranscriptEvidence:
    """What one chat file says about its owner, read once and then followed.

    An active chat grows every few seconds and can have 100 MB, so only what was
    added since the last look is read. That is safe while it is the same file,
    it grew, and the bytes read last are still in their place. A file that was
    replaced, shortened or rewritten is read again from its start. The same holds
    for what an earlier run of Helios left behind.
    """

    def __init__(self, earlier: tuple | None = None) -> None:
        self._lock = threading.Lock()
        self._asked: tuple[int, int] | None = None  # mtime and size the caller saw
        self._seen = (0, 0, 0, 0)  # device, inode, mtime and size of what was read
        self._restart()
        if earlier:
            self._seen, self._offset, self._before, owners, conflict = earlier
            self._providers = set(owners)
            self._result = self._verdict(conflict)

    def _restart(self) -> None:
        self._offset = 0  # just past the last complete line
        self._before = 0, _digest(b"")  # length and hash of the bytes in front of it
        self._providers: set[str] = set()
        self._result = ProviderResolution()

    def _verdict(self, conflict: str = "") -> ProviderResolution:
        if conflict:
            return ProviderResolution(sources=(conflict,), conflicted=True)
        if not self._providers:
            return ProviderResolution()
        return ProviderResolution(provider=next(iter(self._providers)), sources=("transcript",))

    def look(self, path_text: str, session_id: str, mtime_ns: int, size: int) -> ProviderResolution:
        with self._lock:
            if self._asked != (mtime_ns, size):
                try:
                    with open(path_text, "rb") as handle:
                        read = self._follow(handle, session_id)
                except OSError:
                    return ProviderResolution()
                self._asked = (mtime_ns, size)
                if read:
                    self._remember((path_text, session_id), read)
            return self._result

    def _remember(self, key: tuple[str, str], read: int) -> None:
        global _unsaved
        conflict = self._result.sources[0] if self._result.conflicted else ""
        with _found_lock:
            _found_by_now()[key] = self._seen, self._offset, self._before, sorted(self._providers), conflict
            _unsaved += read

    def _follow(self, handle: BinaryIO, session_id: str) -> int:
        """Read what is new, and say how many bytes that were."""
        stat = os.fstat(handle.fileno())
        seen = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
        if seen == self._seen:
            return 0
        length, digest = self._before
        handle.seek(max(0, self._offset - length))
        if (
            seen[:2] != self._seen[:2]
            or stat.st_size <= self._seen[3]
            or _digest(handle.read(length)) != digest
        ):
            self._restart()
            handle.seek(0)
        read = 1
        if not self._result.conflicted:  # no later line can settle a conflict
            read = stat.st_size - self._offset
            self._result, last = self._read(handle, session_id)
            if last:
                self._before = len(last), _digest(last)
        self._seen = seen
        return read

    def _read(self, handle: BinaryIO, session_id: str) -> tuple[ProviderResolution, bytes]:
        """The verdict, and the end of the last complete line."""
        last = b""
        for line in handle:
            if line.endswith(b"\n"):  # the last line may still be growing
                self._offset += len(line)
                last = line[-_LAST_BYTES:]
            if b'"version"' not in line and b'"sessionId"' not in line:
                continue
            try:
                record = json.loads(line.decode("utf-8", "replace"))
            except (json.JSONDecodeError, RecursionError):
                continue
            if not isinstance(record, dict):
                continue
            recorded_id = record.get("sessionId")
            if isinstance(recorded_id, str) and recorded_id and recorded_id != session_id:
                return self._verdict("transcript-session-id-conflict"), last
            # A version marker is provider evidence only on a record that
            # explicitly owns this exact native id.  Arbitrary app JSONL
            # files and records without sessionId must remain unknown.
            if recorded_id != session_id:
                continue
            if provider := _provider_of_version(record.get("version")):
                self._providers.add(provider)
            if len(self._providers) > 1:
                return self._verdict("transcript-conflict"), last
        return self._verdict(), last


@lru_cache(maxsize=8192)
def _transcript_evidence(path_text: str, session_id: str) -> _TranscriptEvidence:
    with _found_lock:
        return _TranscriptEvidence(_found_by_now().get((path_text, session_id)))


def resolve_provider(
    session_id: str,
    transcript_path: Path | None = None,
    *,
    conversation_store=None,
) -> ProviderResolution:
    """Collect all available provider evidence and fail closed on conflict.

    The routing index is authoritative in the common path. If its atomic write
    failed, the per-conversation execution record is a second durable witness;
    the provider-authored transcript version marker is a third. Evidence is
    collected before authority is ranked: disagreement is a conflict, never a
    reason to guess Claude for a GPT thread (or vice versa).
    """
    if not session_id:
        return ProviderResolution()
    evidence: list[tuple[str, str]] = []
    with _lock:
        data = _load()
        index_malformed = _cache_malformed
        recorded_present = session_id in data
        recorded = data.get(session_id, "")
    if index_malformed:
        return ProviderResolution(sources=("index-unreadable",), conflicted=True)
    if recorded_present and recorded not in _KNOWN_PROVIDERS:
        return ProviderResolution(sources=("index-invalid",), conflicted=True)
    if recorded in _KNOWN_PROVIDERS:
        evidence.append(("index", recorded))
    try:
        from helios.backend import conversation_perms

        settings_store = conversation_store or conversation_perms.store()
        conversation_owners = settings_store.providers_for_session(session_id)
    except Exception:
        return ProviderResolution(
            sources=("conversation-settings-unreadable",),
            conflicted=True,
        )
    if conversation_owners - _KNOWN_PROVIDERS or len(conversation_owners) > 1:
        return ProviderResolution(
            sources=("conversation-settings-conflict",),
            conflicted=True,
        )
    if conversation_owners:
        evidence.append(
            ("conversation-settings", next(iter(conversation_owners)))
        )
    if transcript_path is not None:
        try:
            stat = Path(transcript_path).stat()
        except OSError:
            transcript = ProviderResolution()
        else:
            path_text = str(Path(transcript_path))
            transcript = _transcript_evidence(path_text, session_id).look(
                path_text, session_id, stat.st_mtime_ns, stat.st_size
            )
        if transcript.conflicted:
            return transcript
        if transcript.known:
            evidence.append(("transcript", transcript.provider))
    providers = {provider for _source, provider in evidence}
    sources = tuple(source for source, _provider in evidence)
    if len(providers) > 1:
        return ProviderResolution(sources=sources, conflicted=True)
    if not providers:
        return ProviderResolution()
    provider = next(iter(providers))
    return ProviderResolution(provider=provider, sources=sources)


def chip_style(resolution: ProviderResolution | None) -> tuple[str, str, str]:
    """(label, css class, tooltip) for a sidebar backend chip.

    ``None`` means "not resolved yet", which is NOT the same claim as
    "unknown": it renders as an ellipsis, so a pending row never asserts
    ownership it has not established.
    """
    if resolution is None:
        return (
            "…",
            "helios-provider-unknown",
            "Resolving which backend owns this session…",
        )
    if resolution.known:
        if resolution.provider == model_catalog.PROVIDER_OPENAI:
            return ("GPT", "helios-provider-gpt", "GPT (OpenAI) session")
        if resolution.provider == model_catalog.PROVIDER_GOOGLE:
            return ("Gemini", "helios-provider-gemini", "Gemini (Google) session")
        if resolution.provider == model_catalog.PROVIDER_OPENROUTER:
            return ("OR", "helios-provider-openrouter", "OpenRouter session")
        if resolution.provider == model_catalog.PROVIDER_MUSE:
            return ("Muse", "helios-provider-muse", "Muse (Meta) session")
        if resolution.provider == model_catalog.PROVIDER_KIMI:
            return ("Kimi", "helios-provider-kimi", "Kimi Code session")
        if resolution.provider == model_catalog.PROVIDER_ANTHROPIC:
            return ("Claude", "helios-provider-claude", "Claude (Anthropic) session")
        # Explicit, not a fallthrough. `known` only means the provider is in
        # _KNOWN_PROVIDERS and unconflicted; letting anything else land on the
        # Claude branch makes an ownership claim the evidence does not support
        # the moment a fourth provider, a stale value or a typo appears. This
        # chip is a fail-closed surface — falling through to Unknown is the
        # whole contract.
    if resolution.conflicted:
        return (
            "Conflict",
            "helios-provider-conflict",
            "Provider evidence conflicts — view only",
        )
    return (
        "Unknown",
        "helios-provider-unknown",
        "Provider ownership is unknown — view only",
    )


def provider_for(session_id: str) -> str:
    """Return a positively resolved provider, or empty when unsafe to infer."""

    return resolve_provider(session_id).provider


def is_openai(session_id: str) -> bool:
    return provider_for(session_id) == model_catalog.PROVIDER_OPENAI


def is_google(session_id: str) -> bool:
    return provider_for(session_id) == model_catalog.PROVIDER_GOOGLE


def is_openrouter(session_id: str) -> bool:
    return provider_for(session_id) == model_catalog.PROVIDER_OPENROUTER


def set_provider(session_id: str, provider: str) -> bool:
    """Record an explicit provider claim for ``session_id``.

    Both providers are persisted.  Absence is reserved for unknown ownership,
    never used as an implicit Claude claim.
    """
    if not session_id or provider not in _KNOWN_PROVIDERS:
        return False
    global _cache, _cache_malformed
    with _lock:
        data = _load()
        if data.get(session_id) == provider:
            return True
        if data.get(session_id) in _KNOWN_PROVIDERS:
            _log.error(
                "refusing to overwrite %s provider identity from %s to %s",
                session_id,
                data[session_id],
                provider,
            )
            return False
        updated = dict(data)
        updated[session_id] = provider
        if not _save(updated):
            return False
        _cache = updated
        _cache_malformed = False
        return True


def forget(session_id: str) -> bool:
    """Drop a session's entry (e.g. when its transcript is deleted)."""
    if not session_id:
        return False
    global _cache, _cache_malformed
    with _lock:
        data = _load()
        if session_id not in data:
            if _cache_malformed:
                if not _save(dict(data)):
                    return False
                _cache_malformed = False
            return True
        updated = dict(data)
        del updated[session_id]
        if not _save(updated):
            return False
        _cache = updated
        _cache_malformed = False
        return True


def reload() -> None:
    """Drop the in-memory cache so the next read re-reads the file."""
    global _cache, _cache_malformed
    with _lock:
        _cache = None
        _cache_malformed = False
    _transcript_evidence.cache_clear()
