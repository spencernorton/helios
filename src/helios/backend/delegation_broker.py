"""Opt-in short-lived, task-scoped delegation token broker for Helios sessions.

When configured via a private ``0600`` ``delegation.json`` inside the Helios
state directory (or ``$HELIOS_DELEGATION_CONFIG``), Helios exchanges an
operator's long-lived API key for short-lived, audience- and scope-bound
delegation tokens at session launch, injects only the scoped token into the
child environment after :mod:`helios.backend.process.env_scrub` runs, supports
100% offline monotonic HMAC-SHA256 caveat attenuation for delegated child
subagents, and revokes every tracked token generation when its last holder
exits or the window closes.

When unconfigured (the default on a standard install), every entry point is a
fast no-op and no network I/O ever occurs.

GTK-free so the backend test lane and headless tooling can import it directly.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import socket
import ssl
import stat
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from helios.backend.process.env_scrub import (
    RESERVED_DELEGATION_ENV,
    _is_credential_name,
)
from helios.log import get_logger
from helios.paths import bind_state_paths

_log = get_logger("delegation-broker")

CONFIG_PATH: Path
_self = bind_state_paths(__name__, CONFIG_PATH="delegation.json")

CONFIG_VERSION = 1
DEFAULT_TOKEN_PREFIX = "dt_v1"
DEFAULT_TOKEN_ENV = "HELIOS_DELEGATION_TOKEN"
DEFAULT_API_KEY_HEADER = "X-API-Key"
DEFAULT_MINT_PATH = "/sts/token"
DEFAULT_REVOKE_PATH = "/sts/revoke"
DEFAULT_TTL_SECONDS = 900
DEFAULT_SUBAGENT_TTL_SECONDS = 300
DEFAULT_TIMEOUT_SECONDS = 3.0
DEFAULT_TRUST_TIER = "operator"

MIN_TTL_SECONDS = 30
MAX_TTL_SECONDS = 3600
MIN_TIMEOUT_SECONDS = 0.5
MAX_TIMEOUT_SECONDS = 10.0
REFRESH_MARGIN_SECONDS = 60
SUBAGENT_MIN_REMAINING_SECONDS = 15
EXPIRY_CLOCK_SKEW_SECONDS = 30
MAX_CAVEAT_HOPS = 8
MAX_CONFIG_BYTES = 16 * 1024
MAX_KEY_BYTES = 4096
MAX_RESPONSE_BYTES = 64 * 1024
MAX_CONCURRENT_HTTP_WORKERS = 8
MAX_CONCURRENT_REVOKE_WORKERS = 4
GTK_COLD_WAIT_CAP_SECONDS = 0.35

_HEADER_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
# Must stay aligned with sensitive_text._KNOWN_TOKEN_RE so every accepted
# configured token prefix is deterministically scrubbed from transcripts and
# Work records.
_PREFIX_RE = re.compile(r"^(?:[a-z][a-z0-9_]{0,15}_)?dt_v[0-9]+$")
_ITEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_TIER_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_KEY_RE = re.compile(r"^[!-~]{1,512}$")
_PATH_RE = re.compile(r"^/(?!/)[!-~]{0,255}$")
_ALLOWED_METHODS = frozenset(
    {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"}
)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# Environment variables that a delegation config must never target, even if
# their names look credential-shaped.
_FORBIDDEN_TOKEN_ENVS = RESERVED_DELEGATION_ENV
_FORBIDDEN_EXTRA_HEADERS = frozenset(
    {"authorization", "host", "content-type", "content-length", "connection"}
)


class DelegationConfigError(ValueError):
    """Configuration validation error (never carries secret values)."""


class DelegationError(ValueError):
    """Malformed delegation token or disallowed capability widening."""


class DelegationBrokerError(RuntimeError):
    """STS transport or protocol failure (raised only when fail_closed=True)."""


def _canonical_json(obj: Any) -> bytes:
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    if not isinstance(text, str) or not text or "=" in text:
        raise DelegationError("Malformed delegation token encoding")
    pad = "=" * ((4 - len(text) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode((text + pad).encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise DelegationError("Malformed delegation token encoding") from exc
    if _b64u_encode(raw) != text:
        raise DelegationError("Non-canonical delegation token encoding")
    return raw


def caveat_domain_for(token_prefix: str) -> bytes:
    """Domain separator for chained HMAC-SHA256 caveats."""
    if not isinstance(token_prefix, str) or not _PREFIX_RE.fullmatch(token_prefix):
        raise DelegationError("Invalid delegation token prefix")
    return f"{token_prefix.replace('_', '-')}:caveat:".encode("ascii")


def root_domain_for(token_prefix: str) -> bytes:
    """Domain separator for root payload HMAC-SHA256 signing."""
    if not isinstance(token_prefix, str) or not _PREFIX_RE.fullmatch(token_prefix):
        raise DelegationError("Invalid delegation token prefix")
    return f"{token_prefix.replace('_', '-')}:root:".encode("ascii")


def _normalize_path_prefix(raw: object) -> str:
    if not isinstance(raw, str) or not _PATH_RE.fullmatch(raw):
        raise DelegationError("Invalid delegation path prefix")
    if "?" in raw or "#" in raw or "\\" in raw:
        raise DelegationError("Invalid delegation path prefix")
    parts = raw.split("/")
    if any(part in {".", ".."} for part in parts):
        raise DelegationError("Path traversal is not allowed in path prefix")
    if len(raw) > 1 and raw.endswith("/"):
        return raw.rstrip("/")
    return raw


def _prefix_within(child: str, parent: str) -> bool:
    if parent == "/":
        return child.startswith("/")
    return child == parent or child.startswith(parent + "/")


def _normalize_string_set(
    values: Sequence[str] | None,
    *,
    field_name: str,
    allow_empty: bool = False,
    upper: bool = False,
    allowed: frozenset[str] | None = None,
) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
        raise DelegationError(f"{field_name} must be a list of strings")
    cleaned: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            raise DelegationError(f"{field_name} entries must be strings")
        item = raw.strip()
        if upper:
            item = item.upper()
        if not item or "*" in item or not _ITEM_RE.fullmatch(item):
            raise DelegationError(f"Invalid entry in {field_name}")
        if allowed is not None and item not in allowed:
            raise DelegationError(f"Unsupported value in {field_name}")
        cleaned.add(item)
    if not allow_empty and not cleaned:
        raise DelegationError(f"{field_name} must not be empty")
    return tuple(sorted(cleaned))


def _normalize_prefixes(
    values: Sequence[str] | None,
    *,
    allow_empty: bool = True,
) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
        raise DelegationError("path_prefixes must be a list of strings")
    cleaned = sorted({_normalize_path_prefix(raw) for raw in values})
    if not allow_empty and not cleaned:
        raise DelegationError("path_prefixes must not be empty")
    return tuple(cleaned)


def _normalize_tctx(raw: object) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise DelegationError("tctx must be a JSON object")
    out: dict[str, str] = {}
    for key, val in raw.items():
        if key not in {"op", "trust_tier", "note"}:
            raise DelegationError("Unsupported tctx field")
        if not isinstance(val, str):
            raise DelegationError("tctx values must be strings")
        clean = val.strip()
        if not clean or len(clean) > 256 or any(ord(c) < 32 for c in clean):
            raise DelegationError("Invalid tctx value")
        out[key] = clean
    return out


@dataclass(frozen=True, slots=True)
class ParsedDelegationToken:
    """Decoded claims and effective narrowed envelope of a delegation token."""

    prefix: str
    root_b64: str
    root: dict[str, Any]
    caveats: tuple[dict[str, Any], ...]
    tag: bytes
    jti: str
    effective_aud: tuple[str, ...]
    effective_scope: tuple[str, ...]
    effective_methods: tuple[str, ...]
    effective_path_prefixes: tuple[str, ...]
    effective_exp: int
    act_chain: tuple[str, ...]


def parse_token(
    token: str,
    *,
    expected_prefix: str | None = None,
) -> ParsedDelegationToken:
    """Decode a delegation token and compute its monotonic effective claims."""
    if not isinstance(token, str) or not token:
        raise DelegationError("Delegation token must be a non-empty string")
    parts = token.split(".")
    if len(parts) != 4:
        raise DelegationError("Unsupported delegation token format")
    prefix, root_b64, caveats_b64, tag_b64 = parts
    if not _PREFIX_RE.fullmatch(prefix):
        raise DelegationError("Invalid delegation token prefix")
    if expected_prefix is not None and prefix != expected_prefix:
        raise DelegationError("Unexpected delegation token prefix")

    try:
        root = json.loads(_b64u_decode(root_b64).decode("utf-8"))
        caveats_raw = json.loads(_b64u_decode(caveats_b64).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise DelegationError("Malformed delegation token payload") from exc
    tag = _b64u_decode(tag_b64)
    if len(tag) != 32:
        raise DelegationError("Invalid delegation token signature length")
    if not isinstance(root, dict) or not isinstance(caveats_raw, list):
        raise DelegationError("Malformed delegation token structure")
    if len(caveats_raw) > MAX_CAVEAT_HOPS:
        raise DelegationError("Delegation token exceeds maximum caveat depth")

    jti = root.get("jti")
    if not isinstance(jti, str) or not _ITEM_RE.fullmatch(jti):
        raise DelegationError("Delegation token missing valid jti")
    root_exp = root.get("exp")
    if isinstance(root_exp, bool) or not isinstance(root_exp, int) or root_exp <= 0:
        raise DelegationError("Delegation token missing valid exp")

    eff_aud = set(_normalize_string_set(root.get("aud"), field_name="aud"))
    eff_scope = set(_normalize_string_set(root.get("scope"), field_name="scope"))
    root_methods = root.get("methods")
    eff_methods: set[str] | None = (
        set(
            _normalize_string_set(
                root_methods,
                field_name="methods",
                upper=True,
                allowed=_ALLOWED_METHODS,
            )
        )
        if root_methods
        else None
    )
    root_prefixes = root.get("path_prefixes")
    eff_prefixes: tuple[str, ...] = (
        _normalize_prefixes(root_prefixes, allow_empty=False)
        if root_prefixes
        else ()
    )
    eff_exp = root_exp

    act_chain: list[str] = []
    if isinstance(root.get("act_chain"), list):
        for actor in root["act_chain"]:
            if not isinstance(actor, str) or not _ITEM_RE.fullmatch(actor):
                raise DelegationError("Invalid actor in root act_chain")
            act_chain.append(actor)
    elif (
        isinstance(root.get("act"), dict)
        and isinstance(root["act"].get("sub"), str)
        and _ITEM_RE.fullmatch(root["act"]["sub"])
    ):
        act_chain.append(root["act"]["sub"])
    elif isinstance(root.get("actor"), str) and _ITEM_RE.fullmatch(root["actor"]):
        act_chain.append(root["actor"])

    caveats: list[dict[str, Any]] = []
    for cav in caveats_raw:
        if not isinstance(cav, dict) or not cav:
            raise DelegationError("Malformed delegation caveat")
        if "aud" in cav:
            c_aud = set(_normalize_string_set(cav["aud"], field_name="aud"))
            if not c_aud.issubset(eff_aud):
                raise DelegationError("Caveat widens audience")
            eff_aud = c_aud
        if "scope" in cav:
            c_scope = set(_normalize_string_set(cav["scope"], field_name="scope"))
            if not c_scope.issubset(eff_scope):
                raise DelegationError("Caveat widens scope")
            eff_scope = c_scope
        if "methods" in cav:
            c_methods = set(
                _normalize_string_set(
                    cav["methods"],
                    field_name="methods",
                    upper=True,
                    allowed=_ALLOWED_METHODS,
                )
            )
            if eff_methods is not None and not c_methods.issubset(eff_methods):
                raise DelegationError("Caveat widens HTTP methods")
            eff_methods = c_methods
        if "path_prefixes" in cav:
            c_prefixes = _normalize_prefixes(cav["path_prefixes"], allow_empty=False)
            if eff_prefixes and not all(
                any(_prefix_within(cp, pp) for pp in eff_prefixes)
                for cp in c_prefixes
            ):
                raise DelegationError("Caveat widens path prefixes")
            eff_prefixes = c_prefixes
        if "exp" in cav:
            c_exp = cav["exp"]
            if isinstance(c_exp, bool) or not isinstance(c_exp, int) or c_exp <= 0:
                raise DelegationError("Invalid caveat expiry")
            if c_exp > eff_exp:
                raise DelegationError("Caveat extends token expiry")
            eff_exp = c_exp
        if "act_sub" in cav:
            act_sub = cav["act_sub"]
            if not isinstance(act_sub, str) or not _ITEM_RE.fullmatch(act_sub):
                raise DelegationError("Invalid caveat act_sub")
            act_chain.append(act_sub)
        caveats.append(dict(cav))

    return ParsedDelegationToken(
        prefix=prefix,
        root_b64=root_b64,
        root=dict(root),
        caveats=tuple(caveats),
        tag=tag,
        jti=jti,
        effective_aud=tuple(sorted(eff_aud)),
        effective_scope=tuple(sorted(eff_scope)),
        effective_methods=tuple(sorted(eff_methods)) if eff_methods is not None else (),
        effective_path_prefixes=eff_prefixes,
        effective_exp=eff_exp,
        act_chain=tuple(act_chain),
    )


def attenuate_token(
    parent_token: str,
    *,
    act_sub: str = "",
    aud: Sequence[str] | None = None,
    scope: Sequence[str] | None = None,
    methods: Sequence[str] | None = None,
    path_prefixes: Sequence[str] | None = None,
    ttl_seconds: int | None = None,
    exp: int | None = None,
    tctx: dict[str, str] | None = None,
    now: int | None = None,
    caveat_domain: bytes | None = None,
) -> str:
    """Derive a strictly narrower child token offline using chained HMAC-SHA256."""
    parsed = parse_token(parent_token)
    now_ts = int(time.time()) if now is None else int(now)
    if parsed.effective_exp <= now_ts:
        raise DelegationError("Cannot attenuate an expired delegation token")
    if len(parsed.caveats) >= MAX_CAVEAT_HOPS:
        raise DelegationError("Delegation token reached maximum attenuation depth")

    caveat: dict[str, Any] = {}
    if act_sub:
        if not isinstance(act_sub, str) or not _ITEM_RE.fullmatch(act_sub):
            raise DelegationError("Invalid subagent actor identifier")
        caveat["act_sub"] = act_sub

    if aud is not None:
        c_aud = _normalize_string_set(aud, field_name="aud")
        if not set(c_aud).issubset(set(parsed.effective_aud)):
            raise DelegationError("Cannot widen delegation audience")
        caveat["aud"] = list(c_aud)

    if scope is not None:
        c_scope = _normalize_string_set(scope, field_name="scope")
        if not set(c_scope).issubset(set(parsed.effective_scope)):
            raise DelegationError("Cannot widen delegation scope")
        caveat["scope"] = list(c_scope)

    if methods is not None:
        c_methods = _normalize_string_set(
            methods,
            field_name="methods",
            upper=True,
            allowed=_ALLOWED_METHODS,
        )
        if parsed.effective_methods and not set(c_methods).issubset(
            set(parsed.effective_methods)
        ):
            raise DelegationError("Cannot widen delegation HTTP methods")
        caveat["methods"] = list(c_methods)

    if path_prefixes is not None:
        c_prefixes = _normalize_prefixes(path_prefixes, allow_empty=False)
        if parsed.effective_path_prefixes and not all(
            any(_prefix_within(cp, pp) for pp in parsed.effective_path_prefixes)
            for cp in c_prefixes
        ):
            raise DelegationError("Cannot widen delegation path prefixes")
        caveat["path_prefixes"] = list(c_prefixes)

    if exp is not None and ttl_seconds is not None:
        raise DelegationError("Specify at most one of exp or ttl_seconds")
    if exp is not None:
        if isinstance(exp, bool) or not isinstance(exp, int):
            raise DelegationError("exp must be an integer Unix timestamp")
        if exp <= now_ts:
            raise DelegationError("Attenuated token expiry must be in the future")
        if exp > parsed.effective_exp:
            raise DelegationError("Cannot extend delegation token expiry")
        caveat["exp"] = exp
    elif ttl_seconds is not None:
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int):
            raise DelegationError("ttl_seconds must be an integer")
        if ttl_seconds <= 0:
            raise DelegationError("ttl_seconds must be positive")
        clamped = min(now_ts + ttl_seconds, parsed.effective_exp)
        if clamped <= now_ts:
            raise DelegationError("Attenuated token expiry must be in the future")
        caveat["exp"] = clamped

    if tctx is not None:
        clean_tctx = _normalize_tctx(tctx)
        if clean_tctx:
            caveat["tctx"] = clean_tctx

    if not caveat:
        raise DelegationError("Specify at least one narrowing caveat")

    domain = caveat_domain if caveat_domain is not None else caveat_domain_for(parsed.prefix)
    new_caveats = [*parsed.caveats, caveat]
    new_tag = hmac.new(
        parsed.tag,
        domain + _canonical_json(caveat),
        hashlib.sha256,
    ).digest()
    return (
        f"{parsed.prefix}.{parsed.root_b64}."
        f"{_b64u_encode(_canonical_json(new_caveats))}."
        f"{_b64u_encode(new_tag)}"
    )


def verify_token_chain(
    token: str,
    signing_key: bytes,
    *,
    root_domain: bytes | None = None,
    caveat_domain: bytes | None = None,
    now: int | None = None,
) -> ParsedDelegationToken:
    """Verify a delegation token's full root + caveat HMAC chain."""
    if not isinstance(signing_key, (bytes, bytearray)) or len(signing_key) < 16:
        raise DelegationError("Signing key must be at least 16 bytes")
    parsed = parse_token(token)
    r_domain = root_domain if root_domain is not None else root_domain_for(parsed.prefix)
    c_domain = caveat_domain if caveat_domain is not None else caveat_domain_for(parsed.prefix)
    raw_root = _b64u_decode(parsed.root_b64)
    tag = hmac.new(signing_key, r_domain + raw_root, hashlib.sha256).digest()
    for cav in parsed.caveats:
        tag = hmac.new(tag, c_domain + _canonical_json(cav), hashlib.sha256).digest()
    if not hmac.compare_digest(tag, parsed.tag):
        raise DelegationError("Delegation token signature verification failed")
    now_ts = int(time.time()) if now is None else int(now)
    if parsed.effective_exp <= now_ts:
        raise DelegationError("Delegation token has expired")
    return parsed


def _read_private_file(path: Path, *, limit: int, label: str) -> bytes:
    """Read a regular, non-symlink, owner-only (0600) file with a byte cap."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise DelegationConfigError(f"{label} is unreadable or a symlink") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise DelegationConfigError(f"{label} must be a regular file")
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            raise DelegationConfigError(f"{label} must be owned by the current user")
        if os.name == "posix" and info.st_mode & 0o077:
            raise DelegationConfigError(
                f"{label} must not be group- or world-accessible (chmod 600)"
            )
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            data = stream.read(limit + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > limit:
        raise DelegationConfigError(f"{label} exceeds size limit")
    return data


def _validate_endpoint(raw: object, *, allow_loopback_http: bool) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise DelegationConfigError("endpoint must be a non-empty HTTPS URL")
    candidate = raw.strip().rstrip("/")
    parsed = urlparse(candidate)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise DelegationConfigError(
            "endpoint must not contain credentials, query strings, or fragments"
        )
    if not parsed.hostname:
        raise DelegationConfigError("endpoint must include a hostname")
    if parsed.scheme == "https":
        return candidate
    if (
        parsed.scheme == "http"
        and allow_loopback_http
        and parsed.hostname.lower() in _LOOPBACK_HOSTS
    ):
        return candidate
    raise DelegationConfigError("endpoint must use https://")


def _validate_rel_path(raw: object, *, field_name: str) -> str:
    try:
        return _normalize_path_prefix(raw)
    except DelegationError as exc:
        raise DelegationConfigError(f"Invalid {field_name}") from exc


def _validate_token_env(raw: object) -> str:
    if not isinstance(raw, str) or not _ENV_NAME_RE.fullmatch(raw):
        raise DelegationConfigError("token_env must be an uppercase env var name")
    if raw in _FORBIDDEN_TOKEN_ENVS:
        raise DelegationConfigError("token_env targets a reserved environment variable")
    if not _is_credential_name(raw):
        raise DelegationConfigError(
            "token_env must use a credential-shaped name (e.g. *_TOKEN) so env_scrub strips stale values"
        )
    return raw


@dataclass(frozen=True, slots=True)
class DelegationConfig:
    endpoint: str
    api_key_file: Path
    api_key_header: str = DEFAULT_API_KEY_HEADER
    token_env: str = DEFAULT_TOKEN_ENV
    token_prefix: str = DEFAULT_TOKEN_PREFIX
    mint_path: str = DEFAULT_MINT_PATH
    revoke_path: str = DEFAULT_REVOKE_PATH
    default_aud: tuple[str, ...] = ()
    default_scope: tuple[str, ...] = ()
    default_methods: tuple[str, ...] = ()
    default_path_prefixes: tuple[str, ...] = ()
    default_ttl_seconds: int = DEFAULT_TTL_SECONDS
    subagent_ttl_seconds: int = DEFAULT_SUBAGENT_TTL_SECONDS
    subagent_methods: tuple[str, ...] = ("GET",)
    subagent_scope: tuple[str, ...] = ()
    trust_tier: str = DEFAULT_TRUST_TIER
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    fail_closed: bool = False
    extra_headers: tuple[tuple[str, str], ...] = ()

    def read_api_key(self) -> str:
        raw = _read_private_file(
            self.api_key_file,
            limit=MAX_KEY_BYTES,
            label="delegation api_key_file",
        )
        try:
            key = raw.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise DelegationConfigError("delegation api_key_file must be ASCII") from exc
        if not _KEY_RE.fullmatch(key):
            raise DelegationConfigError("delegation api_key_file contains invalid characters")
        return key


def resolve_config_path(path: Path | None = None) -> Path:
    if path is not None:
        return path
    override = os.environ.get("HELIOS_DELEGATION_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    return _self.CONFIG_PATH


def load_config(path: Path | None = None) -> DelegationConfig | None:
    """Load and validate ``delegation.json``. Returns ``None`` if absent or disabled."""
    cfg_path = resolve_config_path(path)
    if not cfg_path.exists() and not cfg_path.is_symlink():
        return None
    raw = _read_private_file(
        cfg_path,
        limit=MAX_CONFIG_BYTES,
        label="delegation configuration",
    )
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise DelegationConfigError("delegation configuration is not valid JSON") from exc
    if not isinstance(data, dict):
        raise DelegationConfigError("delegation configuration must be a JSON object")
    if data.get("version") != CONFIG_VERSION:
        raise DelegationConfigError("Unsupported delegation configuration version")
    if data.get("enabled") is False:
        return None
    if data.get("enabled") not in (True, None):
        raise DelegationConfigError("enabled must be a boolean")

    allow_loopback_http = bool(data.get("allow_loopback_http", False))
    endpoint = _validate_endpoint(
        data.get("endpoint"),
        allow_loopback_http=allow_loopback_http,
    )
    raw_key_file = data.get("api_key_file")
    if not isinstance(raw_key_file, str) or not raw_key_file.strip():
        raise DelegationConfigError("api_key_file must be an absolute path")
    key_path = Path(raw_key_file).expanduser()
    if not key_path.is_absolute():
        raise DelegationConfigError("api_key_file must be an absolute path")

    api_key_header = data.get("api_key_header", DEFAULT_API_KEY_HEADER)
    if not isinstance(api_key_header, str) or not _HEADER_NAME_RE.fullmatch(api_key_header):
        raise DelegationConfigError("Invalid api_key_header")
    token_env = _validate_token_env(data.get("token_env", DEFAULT_TOKEN_ENV))
    token_prefix = data.get("token_prefix", DEFAULT_TOKEN_PREFIX)
    if not isinstance(token_prefix, str) or not _PREFIX_RE.fullmatch(token_prefix):
        raise DelegationConfigError(
            "token_prefix must match the redactable dt_vN format (e.g. dt_v1 or ns_dt_v1)"
        )

    mint_path = _validate_rel_path(
        data.get("mint_path", DEFAULT_MINT_PATH),
        field_name="mint_path",
    )
    revoke_path = _validate_rel_path(
        data.get("revoke_path", DEFAULT_REVOKE_PATH),
        field_name="revoke_path",
    )

    try:
        default_aud = _normalize_string_set(data.get("default_aud"), field_name="default_aud")
        default_scope = _normalize_string_set(
            data.get("default_scope"),
            field_name="default_scope",
        )
        default_methods = (
            _normalize_string_set(
                data.get("default_methods"),
                field_name="default_methods",
                upper=True,
                allowed=_ALLOWED_METHODS,
            )
            if data.get("default_methods") is not None
            else ()
        )
        default_path_prefixes = (
            _normalize_prefixes(data.get("default_path_prefixes"), allow_empty=True)
            if data.get("default_path_prefixes") is not None
            else ()
        )
    except DelegationError as exc:
        raise DelegationConfigError(str(exc)) from exc

    raw_ttl = data.get("default_ttl_seconds", DEFAULT_TTL_SECONDS)
    if (
        isinstance(raw_ttl, bool)
        or not isinstance(raw_ttl, int)
        or not (MIN_TTL_SECONDS <= raw_ttl <= MAX_TTL_SECONDS)
    ):
        raise DelegationConfigError(
            f"default_ttl_seconds must be an integer between {MIN_TTL_SECONDS} and {MAX_TTL_SECONDS}"
        )

    raw_sub_ttl = data.get("subagent_ttl_seconds", min(DEFAULT_SUBAGENT_TTL_SECONDS, raw_ttl))
    if (
        isinstance(raw_sub_ttl, bool)
        or not isinstance(raw_sub_ttl, int)
        or not (MIN_TTL_SECONDS <= raw_sub_ttl <= raw_ttl)
    ):
        raise DelegationConfigError(
            "subagent_ttl_seconds must be between 30 and default_ttl_seconds"
        )

    raw_sub_methods = data.get("subagent_methods")
    if raw_sub_methods is None:
        subagent_methods = (
            ("GET",)
            if (not default_methods or "GET" in default_methods)
            else default_methods
        )
    else:
        try:
            subagent_methods = _normalize_string_set(
                raw_sub_methods,
                field_name="subagent_methods",
                upper=True,
                allowed=_ALLOWED_METHODS,
            )
        except DelegationError as exc:
            raise DelegationConfigError(str(exc)) from exc
        if default_methods and not set(subagent_methods).issubset(set(default_methods)):
            raise DelegationConfigError("subagent_methods must be a subset of default_methods")

    raw_sub_scope = data.get("subagent_scope")
    if raw_sub_scope is None:
        subagent_scope = ()
    else:
        try:
            subagent_scope = _normalize_string_set(
                raw_sub_scope,
                field_name="subagent_scope",
            )
        except DelegationError as exc:
            raise DelegationConfigError(str(exc)) from exc
        if not set(subagent_scope).issubset(set(default_scope)):
            raise DelegationConfigError("subagent_scope must be a subset of default_scope")

    trust_tier = data.get("trust_tier", DEFAULT_TRUST_TIER)
    if not isinstance(trust_tier, str) or not _TIER_RE.fullmatch(trust_tier):
        raise DelegationConfigError("Invalid trust_tier")

    raw_timeout = data.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    if (
        isinstance(raw_timeout, bool)
        or not isinstance(raw_timeout, (int, float))
        or not (MIN_TIMEOUT_SECONDS <= float(raw_timeout) <= MAX_TIMEOUT_SECONDS)
    ):
        raise DelegationConfigError(
            f"timeout_seconds must be between {MIN_TIMEOUT_SECONDS} and {MAX_TIMEOUT_SECONDS}"
        )

    fail_closed = data.get("fail_closed", False)
    if not isinstance(fail_closed, bool):
        raise DelegationConfigError("fail_closed must be a boolean")

    raw_extra = data.get("extra_headers", {})
    if not isinstance(raw_extra, dict):
        raise DelegationConfigError("extra_headers must be an object")
    extra_headers: list[tuple[str, str]] = []
    for k, v in sorted(raw_extra.items()):
        if not isinstance(k, str) or not _HEADER_NAME_RE.fullmatch(k):
            raise DelegationConfigError("Invalid extra_headers key")
        lower_k = k.lower()
        if lower_k in _FORBIDDEN_EXTRA_HEADERS or lower_k == api_key_header.lower():
            raise DelegationConfigError("extra_headers contains a reserved header")
        if not isinstance(v, str) or not v.strip() or any(ord(c) < 32 or ord(c) == 127 for c in v):
            raise DelegationConfigError("Invalid extra_headers value")
        extra_headers.append((k, v.strip()))

    return DelegationConfig(
        endpoint=endpoint,
        api_key_file=key_path,
        api_key_header=api_key_header,
        token_env=token_env,
        token_prefix=token_prefix,
        mint_path=mint_path,
        revoke_path=revoke_path,
        default_aud=default_aud,
        default_scope=default_scope,
        default_methods=default_methods,
        default_path_prefixes=default_path_prefixes,
        default_ttl_seconds=raw_ttl,
        subagent_ttl_seconds=raw_sub_ttl,
        subagent_methods=subagent_methods,
        subagent_scope=subagent_scope,
        trust_tier=trust_tier,
        timeout_seconds=float(raw_timeout),
        fail_closed=fail_closed,
        extra_headers=tuple(extra_headers),
    )


def _is_read_scope(scope_item: str) -> bool:
    lower = scope_item.lower()
    return lower == "read" or lower.endswith(":read") or lower.endswith(".read")


def _narrow_for_permission_mode(
    cfg: DelegationConfig,
    permission_mode: str,
    *,
    aud: Sequence[str] | None = None,
    scope: Sequence[str] | None = None,
    methods: Sequence[str] | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]] | None:
    """Compute effective (aud, scope, methods), clamping Plan mode to read-only."""
    eff_aud = (
        _normalize_string_set(aud, field_name="aud")
        if aud is not None
        else cfg.default_aud
    )
    eff_scope = (
        _normalize_string_set(scope, field_name="scope")
        if scope is not None
        else cfg.default_scope
    )
    eff_methods = (
        _normalize_string_set(
            methods,
            field_name="methods",
            upper=True,
            allowed=_ALLOWED_METHODS,
        )
        if methods is not None
        else cfg.default_methods
    )
    if permission_mode == "plan":
        read_scopes = tuple(s for s in eff_scope if _is_read_scope(s))
        if not read_scopes:
            return None
        if eff_methods and "GET" not in eff_methods:
            return None
        eff_scope = read_scopes
        eff_methods = ("GET",)
    return eff_aud, eff_scope, eff_methods


def _validate_minted_token(
    *,
    parsed: ParsedDelegationToken,
    resp: dict[str, Any],
    eff_aud: tuple[str, ...],
    eff_scope: tuple[str, ...],
    eff_methods: tuple[str, ...],
    eff_prefixes: tuple[str, ...],
    eff_ttl: int,
    now: int,
) -> None:
    """Verify the minted token satisfies the requested authorization envelope."""
    if "jti" in resp and resp["jti"] != parsed.jti:
        raise DelegationBrokerError("STS response jti disagrees with token claims")
    if "exp" in resp:
        resp_exp = resp["exp"]
        if isinstance(resp_exp, bool) or not isinstance(resp_exp, int) or resp_exp != parsed.effective_exp:
            raise DelegationBrokerError("STS response exp disagrees with token claims")
    if parsed.effective_exp <= now:
        raise DelegationBrokerError("STS returned an already-expired token")
    if parsed.effective_exp > now + eff_ttl + EXPIRY_CLOCK_SKEW_SECONDS:
        raise DelegationBrokerError("STS returned a token exceeding requested TTL")
    if not set(parsed.effective_aud).issubset(set(eff_aud)):
        raise DelegationBrokerError("STS returned broader audience than requested")
    if not set(parsed.effective_scope).issubset(set(eff_scope)):
        raise DelegationBrokerError("STS returned broader scope than requested")
    if eff_methods:
        if not parsed.effective_methods or not set(parsed.effective_methods).issubset(set(eff_methods)):
            raise DelegationBrokerError("STS returned broader HTTP methods than requested")
    if eff_prefixes:
        if not parsed.effective_path_prefixes or not all(
            any(_prefix_within(cp, pp) for pp in eff_prefixes)
            for cp in parsed.effective_path_prefixes
        ):
            raise DelegationBrokerError("STS returned broader path prefixes than requested")


EnvelopeKey = tuple[
    str,
    str,
    str,
    str,
    str,
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    int,
]


@dataclass(slots=True)
class DelegationLease:
    envelope_key: EnvelopeKey
    work_id: str
    posture_tag: str
    jti: str
    token: str = field(repr=False)
    expires_at: int
    token_env: str
    token_prefix: str
    endpoint: str
    revoke_path: str
    api_key_header: str
    api_key_file: Path
    extra_headers: tuple[tuple[str, str], ...]
    timeout_seconds: float
    ref_drivers: set[int] = field(default_factory=set)
    revoking: bool = False


class DelegationBroker:
    """Lifecycle manager for per-Work delegation tokens and subagent attenuation.

    Every issued root token generation is tracked independently by ``jti`` so
    refreshes, envelope changes, and concurrent launches never orphan a
    revocation obligation.
    """

    def __init__(
        self,
        *,
        config_path: Path | None = None,
        clock: Any = time.time,
        hostname: str | None = None,
    ) -> None:
        self._config_path = config_path
        self._clock = clock
        self._hostname = hostname or socket.gethostname()
        self._lock = threading.RLock()
        self._epoch = 0
        self._leases_by_jti: dict[str, DelegationLease] = {}
        self._active_by_envelope: dict[EnvelopeKey, str] = {}
        self._driver_to_jti: dict[int, str] = {}
        self._inflight_drivers: dict[int, object] = {}
        self._inflight_mints: dict[EnvelopeKey, threading.Event] = {}
        self._http_slots = threading.BoundedSemaphore(MAX_CONCURRENT_HTTP_WORKERS)
        self._revoke_slots = threading.BoundedSemaphore(MAX_CONCURRENT_REVOKE_WORKERS)

    def _now(self) -> int:
        return int(self._clock())

    def _post_json(
        self,
        *,
        url: str,
        api_key_header: str,
        api_key: str,
        extra_headers: tuple[tuple[str, str], ...],
        payload: dict[str, Any],
        timeout: float,
        caller_wait: float | None = None,
        on_late_json: Any = None,
        slot_semaphore: threading.BoundedSemaphore | None = None,
        wait_for_slot: bool = False,
    ) -> dict[str, Any]:
        """POST JSON with bounded concurrency, socket-level deadline cutoff, and atomic handoff.

        Uses ``http.client`` directly so redirects are never followed and
        ambient proxy env vars are ignored. A timer aborts the underlying socket
        at ``timeout`` so slow-drip responses cannot hang worker threads. When
        ``caller_wait`` < ``timeout``, a lock-synchronized state machine ensures
        each 2xx response has exactly one consumer: the caller or ``on_late_json``.
        """
        parsed_url = urlparse(url)
        host = parsed_url.hostname
        if not host:
            raise DelegationBrokerError("Invalid STS endpoint URL")
        scheme = parsed_url.scheme.lower()
        port = parsed_url.port or (443 if scheme == "https" else 80)
        path = parsed_url.path or "/"

        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Connection": "close",
            api_key_header: api_key,
        }
        for key, value in extra_headers:
            headers[key] = value

        io_timeout = max(0.05, float(timeout))
        wait_budget = io_timeout if caller_wait is None else min(io_timeout, max(0.05, float(caller_wait)))
        io_deadline = time.monotonic() + io_timeout
        caller_deadline = time.monotonic() + wait_budget

        sem = slot_semaphore if slot_semaphore is not None else self._http_slots
        if wait_for_slot:
            slot_wait = max(0.01, caller_deadline - time.monotonic())
            if not sem.acquire(blocking=True, timeout=slot_wait):
                raise DelegationBrokerError("STS request concurrency limit reached")
        elif not sem.acquire(blocking=False):
            raise DelegationBrokerError("STS request concurrency limit reached")

        done = threading.Event()
        state_lock = threading.Lock()
        state: dict[str, Any] = {"status": "pending", "parsed": None, "error": None}

        def _worker() -> None:
            conn: http.client.HTTPConnection | None = None
            resp_obj: http.client.HTTPResponse | None = None
            body_sock: Any = None
            conn_lock = threading.Lock()
            late_payload: dict[str, Any] | None = None

            def _abort_conn() -> None:
                with conn_lock:
                    c = conn
                    r = resp_obj
                    s = body_sock
                for candidate in (s, getattr(c, "sock", None)):
                    if candidate is not None:
                        try:
                            candidate.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        try:
                            candidate.close()
                        except OSError:
                            pass
                if r is not None:
                    try:
                        r.close()
                    except Exception:
                        pass
                if c is not None:
                    try:
                        c.close()
                    except Exception:
                        pass

            killer = threading.Timer(io_timeout, _abort_conn)
            killer.daemon = True
            killer.start()
            try:
                remaining = max(0.05, io_deadline - time.monotonic())
                if scheme == "https":
                    local_conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                        host,
                        port,
                        timeout=remaining,
                        context=ssl.create_default_context(),
                    )
                else:
                    local_conn = http.client.HTTPConnection(
                        host,
                        port,
                        timeout=remaining,
                    )
                with conn_lock:
                    conn = local_conn
                local_conn.request("POST", path, body=body, headers=headers)
                resp = local_conn.getresponse()
                # When a server sends Connection: close (or HTTP/1.0), Python's
                # HTTPConnection detaches local_conn.sock and moves socket
                # ownership into resp.fp.raw._sock. Pin it so the deadline timer
                # and per-chunk timeouts always control the live response socket.
                raw_sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
                active_sock = raw_sock or getattr(local_conn, "sock", None)
                with conn_lock:
                    resp_obj = resp
                    body_sock = active_sock
                if resp.status < 200 or resp.status >= 300:
                    raise DelegationBrokerError(f"STS request failed with HTTP {resp.status}")
                chunks: list[bytes] = []
                total = 0
                while True:
                    rem = io_deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError("STS request exceeded overall deadline")
                    if active_sock is not None:
                        try:
                            active_sock.settimeout(max(0.05, rem))
                        except OSError:
                            pass
                    chunk = resp.read(min(8192, MAX_RESPONSE_BYTES + 1 - total))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        raise DelegationBrokerError("STS response exceeded size limit")
                raw_body = b"".join(chunks)
                try:
                    decoded = json.loads(raw_body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError, RecursionError) as exc:
                    raise DelegationBrokerError("STS returned invalid JSON") from exc
                if not isinstance(decoded, dict):
                    raise DelegationBrokerError("STS response must be a JSON object")
                with state_lock:
                    if state["status"] == "pending":
                        state["status"] = "done"
                        state["parsed"] = decoded
                    else:
                        late_payload = decoded
            except BaseException as exc:  # noqa: BLE001 — marshalled to caller
                err: Exception = (
                    exc
                    if isinstance(exc, DelegationBrokerError)
                    else DelegationBrokerError(f"STS request failed: {exc}")
                )
                with state_lock:
                    if state["status"] == "pending":
                        state["status"] = "error"
                        state["error"] = err
            finally:
                killer.cancel()
                with conn_lock:
                    c = conn
                    r = resp_obj
                    conn = None
                    resp_obj = None
                    body_sock = None
                if r is not None:
                    try:
                        r.close()
                    except Exception:
                        pass
                if c is not None:
                    try:
                        c.close()
                    except Exception:
                        pass
                done.set()
                sem.release()
                if late_payload is not None and callable(on_late_json):
                    try:
                        on_late_json(late_payload)
                    except Exception:
                        pass

        try:
            thread = threading.Thread(
                target=_worker,
                name="helios-delegation-http",
                daemon=True,
            )
            thread.start()
        except Exception as exc:
            sem.release()
            raise DelegationBrokerError(f"STS worker failed to start: {exc}") from exc

        done.wait(max(0.0, caller_deadline - time.monotonic()))
        with state_lock:
            if state["status"] == "pending":
                state["status"] = "abandoned"
                raise DelegationBrokerError("STS request timed out")
            if state["status"] == "error":
                raise state["error"]
            return state["parsed"]

    def _safe_load_config(self) -> DelegationConfig | None:
        try:
            return load_config(self._config_path)
        except DelegationConfigError as exc:
            _log.warning("delegation broker disabled due to invalid config: %s", exc)
            return None

    def _detach_driver_locked(self, driver_id: int) -> DelegationLease | None:
        """Remove driver_id from its prior lease; mark unreferenced live lease revoking."""
        old_jti = self._driver_to_jti.pop(driver_id, None)
        if old_jti is None:
            return None
        old_lease = self._leases_by_jti.get(old_jti)
        if old_lease is None:
            return None
        old_lease.ref_drivers.discard(driver_id)
        if not old_lease.ref_drivers:
            if self._active_by_envelope.get(old_lease.envelope_key) == old_jti:
                self._active_by_envelope.pop(old_lease.envelope_key, None)
            if old_lease.expires_at <= self._now():
                self._leases_by_jti.pop(old_jti, None)
                return None
            old_lease.revoking = True
            return old_lease
        return None

    def _attach_driver_locked(
        self,
        driver_id: int,
        lease: DelegationLease,
    ) -> DelegationLease | None:
        """Atomically bind driver_id to one concrete lease generation."""
        if self._driver_to_jti.get(driver_id) == lease.jti:
            lease.ref_drivers.add(driver_id)
            return None
        evicted = self._detach_driver_locked(driver_id)
        lease.ref_drivers.add(driver_id)
        self._driver_to_jti[driver_id] = lease.jti
        return evicted

    def _complete_revoke(self, lease: DelegationLease, *, reason: str, timeout: float | None = None) -> bool:
        ok = self._revoke_lease(lease, reason=reason, timeout=timeout)
        if ok:
            with self._lock:
                cur = self._leases_by_jti.get(lease.jti)
                if cur is lease and not cur.ref_drivers:
                    self._leases_by_jti.pop(lease.jti, None)
        return ok

    def _schedule_revoke(self, lease: DelegationLease | None, *, reason: str, blocking: bool = False) -> None:
        if lease is None:
            return
        with self._lock:
            if lease.expires_at <= self._now():
                cur = self._leases_by_jti.get(lease.jti)
                if cur is lease and not cur.ref_drivers:
                    self._leases_by_jti.pop(lease.jti, None)
                return
            lease.revoking = True
            self._leases_by_jti.setdefault(lease.jti, lease)
        if blocking:
            self._complete_revoke(lease, reason=reason)
        else:
            threading.Thread(
                target=self._complete_revoke,
                args=(lease,),
                kwargs={"reason": reason},
                name="helios-delegation-revoke",
                daemon=True,
            ).start()

    def _select_parent_lease_locked(
        self,
        work_id: str,
        *,
        permission_mode: str = "",
    ) -> DelegationLease | None:
        clean_id = work_id.strip()
        if not clean_id:
            return None
        now = self._now()
        preferred = ("plan", "default") if permission_mode == "plan" else ("default", "plan")
        for posture in preferred:
            candidates = [
                lease
                for lease in self._leases_by_jti.values()
                if (
                    not lease.revoking
                    and lease.work_id == clean_id
                    and lease.posture_tag == posture
                    and lease.expires_at - now >= SUBAGENT_MIN_REMAINING_SECONDS
                )
            ]
            if candidates:
                # Prefer the freshest active generation for this Work/posture.
                return max(candidates, key=lambda item: item.expires_at)
        return None

    def _derive_subagent_token(
        self,
        parent_token: str,
        cfg: DelegationConfig,
        subagent_actor: str,
        *,
        permission_mode: str = "",
        aud: Sequence[str] | None = None,
        scope: Sequence[str] | None = None,
        methods: Sequence[str] | None = None,
        path_prefixes: Sequence[str] | None = None,
        ttl_seconds: int | None = None,
    ) -> str | None:
        now = self._now()
        try:
            parsed = parse_token(parent_token)
            eff_aud = aud
            if eff_aud is not None:
                eff_aud = sorted(set(eff_aud) & set(parsed.effective_aud))
                if not eff_aud:
                    return None

            base_scopes = set(parsed.effective_scope)
            if cfg.subagent_scope:
                base_scopes &= set(cfg.subagent_scope)
            if scope is not None:
                base_scopes &= set(scope)
            if permission_mode == "plan":
                base_scopes = {s for s in base_scopes if _is_read_scope(s)}
            if not base_scopes:
                return None

            base_methods: set[str] | None = (
                set(parsed.effective_methods) if parsed.effective_methods else None
            )
            if cfg.subagent_methods:
                sub_m = set(cfg.subagent_methods)
                base_methods = sub_m if base_methods is None else (base_methods & sub_m)
            if methods is not None:
                req_m = {m.strip().upper() for m in methods if m.strip()}
                base_methods = req_m if base_methods is None else (base_methods & req_m)
            if permission_mode == "plan":
                base_methods = (
                    {"GET"} if (base_methods is None or "GET" in base_methods) else set()
                )
            if base_methods is not None and not base_methods:
                return None

            sub_ttl = cfg.subagent_ttl_seconds if ttl_seconds is None else min(
                int(ttl_seconds), cfg.subagent_ttl_seconds
            )
            sub_ttl = max(1, sub_ttl)

            return attenuate_token(
                parent_token,
                act_sub=subagent_actor,
                aud=eff_aud,
                scope=sorted(base_scopes),
                methods=sorted(base_methods) if base_methods is not None else None,
                path_prefixes=path_prefixes,
                ttl_seconds=sub_ttl,
                now=now,
            )
        except DelegationError as exc:
            _log.warning("offline subagent token attenuation failed: %s", exc)
            return None

    def prefetch_for_work_async(
        self,
        *,
        work_id: str,
        provider: str,
        permission_mode: str = "",
    ) -> None:
        """Warm a Work's delegation lease off the UI thread so launch hits memory."""
        clean_id = work_id.strip()
        if not clean_id:
            return
        cfg_path = resolve_config_path(self._config_path)
        if not cfg_path.exists():
            return
        posture_tag = "plan" if permission_mode == "plan" else "default"
        now = self._now()
        with self._lock:
            for lease in self._leases_by_jti.values():
                if (
                    not lease.revoking
                    and lease.work_id == clean_id
                    and lease.posture_tag == posture_tag
                    and lease.expires_at - now >= REFRESH_MARGIN_SECONDS
                ):
                    return
        thread = threading.Thread(
            target=self._prefetch_worker,
            kwargs={
                "work_id": clean_id,
                "provider": provider,
                "permission_mode": permission_mode,
            },
            name="helios-delegation-prefetch",
            daemon=True,
        )
        thread.start()

    def _prefetch_worker(
        self,
        *,
        work_id: str,
        provider: str,
        permission_mode: str,
    ) -> None:
        try:
            self._acquire_or_mint(
                driver_id=None,
                work_id=work_id,
                provider=provider,
                permission_mode=permission_mode,
                max_wait_seconds=None,
            )
        except Exception as exc:  # noqa: BLE001 — background prefetch is best-effort
            _log.debug("delegation prefetch skipped: %s", exc)

    def acquire_env_for_driver(
        self,
        driver_id: int,
        *,
        work_id: str = "",
        provider: str = "",
        permission_mode: str = "",
        parent_work_id: str = "",
        subagent_actor: str = "",
        aud: Sequence[str] | None = None,
        scope: Sequence[str] | None = None,
        methods: Sequence[str] | None = None,
        path_prefixes: Sequence[str] | None = None,
        ttl_seconds: int | None = None,
        max_wait_seconds: float | None = None,
    ) -> dict[str, str]:
        """Mint, reuse, or offline-attenuate a scoped token env dict for a driver.

        When ``max_wait_seconds`` is set (e.g. from the GTK launch path) and
        ``fail_closed`` is false, a cold cache waits at most ``max_wait_seconds``
        before returning ``{}`` without freezing the UI thread.
        """
        driver_token = object()
        with self._lock:
            self._inflight_drivers[driver_id] = driver_token
        try:
            cfg = self._safe_load_config()
            if cfg is None:
                return {}

            # Subagent path: atomically pin one concrete parent lease generation,
            # reserve driver_id on it before releasing the lock, derive offline,
            # and roll back on failure. Never falls through to mint a root token.
            if parent_work_id:
                evicted: DelegationLease | None = None
                with self._lock:
                    if self._inflight_drivers.get(driver_id) is not driver_token:
                        return {}
                    parent_lease = self._select_parent_lease_locked(
                        parent_work_id,
                        permission_mode=permission_mode,
                    )
                    if parent_lease is None:
                        return {}
                    evicted = self._attach_driver_locked(driver_id, parent_lease)
                    parent_token = parent_lease.token
                    token_env = parent_lease.token_env
                self._schedule_revoke(evicted, reason="helios_driver_rebound")
                attenuated = self._derive_subagent_token(
                    parent_token,
                    cfg,
                    subagent_actor or f"subagent:{provider or 'child'}",
                    permission_mode=permission_mode,
                    aud=aud,
                    scope=scope,
                    methods=methods,
                    path_prefixes=path_prefixes,
                    ttl_seconds=ttl_seconds,
                )
                if attenuated is None:
                    rollback_lease: DelegationLease | None = None
                    with self._lock:
                        if self._inflight_drivers.get(driver_id) is driver_token:
                            rollback_lease = self._detach_driver_locked(driver_id)
                    self._schedule_revoke(
                        rollback_lease,
                        reason="helios_subagent_attenuation_failed",
                    )
                    if cfg.fail_closed:
                        raise DelegationBrokerError(
                            "Could not attenuate parent delegation lease for subagent"
                        )
                    return {}
                with self._lock:
                    if self._inflight_drivers.get(driver_id) is not driver_token:
                        return {}
                return {token_env: attenuated}

            return self._acquire_or_mint(
                driver_id=driver_id,
                work_id=work_id,
                provider=provider,
                permission_mode=permission_mode,
                aud=aud,
                scope=scope,
                methods=methods,
                path_prefixes=path_prefixes,
                ttl_seconds=ttl_seconds,
                max_wait_seconds=max_wait_seconds,
                _config=cfg,
                _driver_token=driver_token,
            )
        finally:
            with self._lock:
                if self._inflight_drivers.get(driver_id) is driver_token:
                    self._inflight_drivers.pop(driver_id, None)

    def _acquire_or_mint(
        self,
        *,
        driver_id: int | None,
        work_id: str = "",
        provider: str = "",
        permission_mode: str = "",
        aud: Sequence[str] | None = None,
        scope: Sequence[str] | None = None,
        methods: Sequence[str] | None = None,
        path_prefixes: Sequence[str] | None = None,
        ttl_seconds: int | None = None,
        max_wait_seconds: float | None = None,
        _config: DelegationConfig | None = None,
        _driver_token: object | None = None,
    ) -> dict[str, str]:
        cfg = _config if _config is not None else self._safe_load_config()
        if cfg is None:
            return {}
        try:
            posture = _narrow_for_permission_mode(
                cfg,
                permission_mode,
                aud=aud,
                scope=scope,
                methods=methods,
            )
            eff_prefixes = (
                _normalize_prefixes(path_prefixes, allow_empty=True)
                if path_prefixes is not None
                else cfg.default_path_prefixes
            )
        except DelegationError as exc:
            _log.warning("delegation scope resolution rejected: %s", exc)
            if cfg.fail_closed:
                raise DelegationBrokerError(str(exc)) from exc
            return {}
        if posture is None:
            return {}
        eff_aud, eff_scope, eff_methods = posture
        eff_ttl = cfg.default_ttl_seconds if ttl_seconds is None else int(ttl_seconds)
        eff_ttl = max(MIN_TTL_SECONDS, min(eff_ttl, MAX_TTL_SECONDS))

        clean_work_id = work_id.strip()
        lease_scope_key = clean_work_id or (f"driver:{driver_id}" if driver_id is not None else "prefetch")
        posture_tag = "plan" if permission_mode == "plan" else "default"
        envelope_key: EnvelopeKey = (
            lease_scope_key,
            posture_tag,
            cfg.endpoint,
            cfg.token_env,
            cfg.token_prefix,
            eff_aud,
            eff_scope,
            eff_methods,
            eff_prefixes,
            eff_ttl,
        )

        # Single-flight cache check / claim for this exact authorization envelope
        # under one monotonic acquisition deadline spanning waits and minting.
        wait_limit = (
            cfg.timeout_seconds
            if (cfg.fail_closed or max_wait_seconds is None)
            else min(cfg.timeout_seconds, max(0.05, float(max_wait_seconds)))
        )
        acq_deadline = time.monotonic() + wait_limit
        flight_event: threading.Event | None = None
        is_owner = False
        start_epoch = 0
        owns_driver_token = driver_id is not None and _driver_token is None
        driver_token: object | None = (
            _driver_token if _driver_token is not None else (object() if driver_id is not None else None)
        )
        if owns_driver_token and driver_id is not None:
            with self._lock:
                self._inflight_drivers[driver_id] = driver_token

        try:
            while True:
                now = self._now()
                evicted: DelegationLease | None = None
                cancelled_driver = False
                with self._lock:
                    if driver_id is not None and self._inflight_drivers.get(driver_id) is not driver_token:
                        cancelled_driver = True
                        break
                    active_jti = self._active_by_envelope.get(envelope_key)
                    existing = self._leases_by_jti.get(active_jti) if active_jti else None
                    if (
                        existing is not None
                        and not existing.revoking
                        and existing.expires_at - now >= REFRESH_MARGIN_SECONDS
                        and existing.expires_at <= now + eff_ttl + EXPIRY_CLOCK_SKEW_SECONDS
                    ):
                        if driver_id is not None:
                            evicted = self._attach_driver_locked(driver_id, existing)
                        token = existing.token
                        token_env = existing.token_env
                        break
                    inflight = self._inflight_mints.get(envelope_key)
                    if inflight is None:
                        if time.monotonic() >= acq_deadline:
                            if cfg.fail_closed:
                                raise DelegationBrokerError("Timed out waiting for delegation token mint")
                            return {}
                        flight_event = threading.Event()
                        self._inflight_mints[envelope_key] = flight_event
                        start_epoch = self._epoch
                        is_owner = True
                        token = ""
                        token_env = cfg.token_env
                        break
                remaining = acq_deadline - time.monotonic()
                if remaining <= 0 or not inflight.wait(timeout=remaining):
                    if cfg.fail_closed:
                        raise DelegationBrokerError("Timed out waiting for delegation token mint")
                    return {}
            if cancelled_driver:
                return {}
            if not is_owner:
                self._schedule_revoke(evicted, reason="helios_driver_rebound")
                return {token_env: token}

            # We own the single-flight slot for envelope_key. Release unconditionally
            # in finally so unexpected errors can never wedge the envelope.
            evicted_old: DelegationLease | None = None
            evicted_idle: DelegationLease | None = None
            invalidated_lease: DelegationLease | None = None
            invalidated_reason = "helios_shutdown_invalidated"
            result_env: dict[str, str] = {}
            try:
                remaining = acq_deadline - time.monotonic()
                if remaining <= 0:
                    raise DelegationBrokerError("STS request timed out")
                lease = self._mint_envelope(
                    cfg=cfg,
                    envelope_key=envelope_key,
                    work_id=clean_work_id,
                    posture_tag=posture_tag,
                    provider=provider,
                    permission_mode=permission_mode,
                    eff_aud=eff_aud,
                    eff_scope=eff_scope,
                    eff_methods=eff_methods,
                    eff_prefixes=eff_prefixes,
                    eff_ttl=eff_ttl,
                    timeout=cfg.timeout_seconds,
                    caller_wait=remaining,
                )
                with self._lock:
                    driver_cancelled = (
                        driver_id is not None
                        and self._inflight_drivers.get(driver_id) is not driver_token
                    )
                    if self._epoch != start_epoch:
                        invalidated_lease = lease
                        invalidated_reason = "helios_shutdown_invalidated"
                    elif driver_cancelled:
                        invalidated_lease = lease
                        invalidated_reason = "helios_driver_released_during_mint"
                    else:
                        prev_jti = self._active_by_envelope.get(envelope_key)
                        if prev_jti and prev_jti != lease.jti:
                            prev_lease = self._leases_by_jti.get(prev_jti)
                            if prev_lease is not None and not prev_lease.ref_drivers:
                                if prev_lease.expires_at <= self._now():
                                    self._leases_by_jti.pop(prev_jti, None)
                                else:
                                    prev_lease.revoking = True
                                    evicted_idle = prev_lease
                        self._leases_by_jti[lease.jti] = lease
                        self._active_by_envelope[envelope_key] = lease.jti
                        if driver_id is not None:
                            evicted_old = self._attach_driver_locked(driver_id, lease)
                        result_env = {lease.token_env: lease.token}
            except (DelegationConfigError, DelegationError, DelegationBrokerError) as exc:
                _log.warning("delegation token mint failed: %s", exc)
                if cfg.fail_closed:
                    raise DelegationBrokerError(str(exc)) from exc
                return {}
            except Exception as exc:  # noqa: BLE001 — sanitize unexpected parse/runtime failures
                _log.warning("delegation token mint failed unexpectedly: %s", exc)
                if cfg.fail_closed:
                    raise DelegationBrokerError("Delegation token mint failed") from exc
                return {}
            finally:
                with self._lock:
                    if self._inflight_mints.get(envelope_key) is flight_event:
                        self._inflight_mints.pop(envelope_key, None)
                    if flight_event is not None:
                        flight_event.set()

            if invalidated_lease is not None:
                self._schedule_revoke(invalidated_lease, reason=invalidated_reason)
                if cfg.fail_closed and invalidated_reason == "helios_shutdown_invalidated":
                    raise DelegationBrokerError("Delegation broker reset during mint")
                return {}
            self._schedule_revoke(evicted_old, reason="helios_driver_rebound")
            self._schedule_revoke(evicted_idle, reason="helios_prefetch_superseded")
            return result_env
        finally:
            if owns_driver_token and driver_id is not None:
                with self._lock:
                    if self._inflight_drivers.get(driver_id) is driver_token:
                        self._inflight_drivers.pop(driver_id, None)

    def _mint_envelope(
        self,
        *,
        cfg: DelegationConfig,
        envelope_key: EnvelopeKey,
        work_id: str,
        posture_tag: str,
        provider: str,
        permission_mode: str,
        eff_aud: tuple[str, ...],
        eff_scope: tuple[str, ...],
        eff_methods: tuple[str, ...],
        eff_prefixes: tuple[str, ...],
        eff_ttl: int,
        timeout: float,
        caller_wait: float | None = None,
    ) -> DelegationLease:
        actor_suffix = re.sub(r"[^A-Za-z0-9._:-]+", "-", provider or "session").strip("-") or "session"
        body: dict[str, Any] = {
            "actor": f"helios:{actor_suffix}",
            "host": self._hostname,
            "aud": list(eff_aud),
            "scope": list(eff_scope),
            "ttl_seconds": eff_ttl,
        }
        if work_id:
            body["work_id"] = work_id
        if eff_methods:
            body["methods"] = list(eff_methods)
        if eff_prefixes:
            body["path_prefixes"] = list(eff_prefixes)
        tctx: dict[str, str] = {"trust_tier": cfg.trust_tier}
        if permission_mode:
            tctx["note"] = f"mode:{permission_mode}"
        body["tctx"] = tctx

        def _extract_cleanup_info(raw_resp: dict[str, Any]) -> tuple[str | None, int]:
            resp_exp = raw_resp.get("exp")
            int_resp_exp = (
                resp_exp
                if isinstance(resp_exp, int) and not isinstance(resp_exp, bool) and resp_exp > 0
                else 0
            )
            fallback_exp = max(self._now() + max(eff_ttl, MAX_TTL_SECONDS), int_resp_exp)
            raw_tok = raw_resp.get("token")
            if isinstance(raw_tok, str):
                try:
                    parsed_cleanup = parse_token(raw_tok)
                    return parsed_cleanup.jti, max(parsed_cleanup.effective_exp, int_resp_exp)
                except DelegationError:
                    pass
            top_jti = raw_resp.get("jti")
            if isinstance(top_jti, str) and _ITEM_RE.fullmatch(top_jti):
                return top_jti, fallback_exp
            return None, fallback_exp

        def _make_cleanup_lease(cleanup_jti: str, exp_ts: int) -> DelegationLease:
            return DelegationLease(
                envelope_key=envelope_key,
                work_id=work_id,
                posture_tag=posture_tag,
                jti=cleanup_jti,
                token="",
                expires_at=exp_ts,
                token_env=cfg.token_env,
                token_prefix=cfg.token_prefix,
                endpoint=cfg.endpoint,
                revoke_path=cfg.revoke_path,
                api_key_header=cfg.api_key_header,
                api_key_file=cfg.api_key_file,
                extra_headers=cfg.extra_headers,
                timeout_seconds=cfg.timeout_seconds,
            )

        def _revoke_late(late_resp: dict[str, Any]) -> None:
            late_jti, late_exp = _extract_cleanup_info(late_resp)
            if late_jti:
                self._schedule_revoke(
                    _make_cleanup_lease(late_jti, late_exp),
                    reason="helios_mint_timed_out",
                    blocking=True,
                )

        api_key = cfg.read_api_key()
        resp = self._post_json(
            url=cfg.endpoint + cfg.mint_path,
            api_key_header=cfg.api_key_header,
            api_key=api_key,
            extra_headers=cfg.extra_headers,
            payload=body,
            timeout=timeout,
            caller_wait=caller_wait,
            on_late_json=_revoke_late,
        )
        try:
            token = resp.get("token")
            if not isinstance(token, str) or not token.startswith(f"{cfg.token_prefix}."):
                raise DelegationBrokerError("STS did not return a valid delegation token")
            parsed = parse_token(token, expected_prefix=cfg.token_prefix)
            _validate_minted_token(
                parsed=parsed,
                resp=resp,
                eff_aud=eff_aud,
                eff_scope=eff_scope,
                eff_methods=eff_methods,
                eff_prefixes=eff_prefixes,
                eff_ttl=eff_ttl,
                now=self._now(),
            )
        except (DelegationError, DelegationBrokerError):
            cleanup_jti, cleanup_exp = _extract_cleanup_info(resp)
            if cleanup_jti:
                self._schedule_revoke(
                    _make_cleanup_lease(cleanup_jti, cleanup_exp),
                    reason="helios_policy_validation_rejected",
                )
            raise

        return DelegationLease(
            envelope_key=envelope_key,
            work_id=work_id,
            posture_tag=posture_tag,
            jti=parsed.jti,
            token=token,
            expires_at=parsed.effective_exp,
            token_env=cfg.token_env,
            token_prefix=cfg.token_prefix,
            endpoint=cfg.endpoint,
            revoke_path=cfg.revoke_path,
            api_key_header=cfg.api_key_header,
            api_key_file=cfg.api_key_file,
            extra_headers=cfg.extra_headers,
            timeout_seconds=cfg.timeout_seconds,
        )

    def attenuate_for_subagent(
        self,
        work_id: str,
        subagent_actor: str,
        *,
        permission_mode: str = "",
        aud: Sequence[str] | None = None,
        scope: Sequence[str] | None = None,
        methods: Sequence[str] | None = None,
        path_prefixes: Sequence[str] | None = None,
        ttl_seconds: int | None = None,
        _config: DelegationConfig | None = None,
    ) -> str | None:
        """Derive a narrower offline token from an active Work lease."""
        if not work_id.strip():
            return None
        cfg = _config if _config is not None else self._safe_load_config()
        if cfg is None:
            return None
        with self._lock:
            lease = self._select_parent_lease_locked(
                work_id,
                permission_mode=permission_mode,
            )
            if lease is None:
                return None
            parent_token = lease.token
        return self._derive_subagent_token(
            parent_token,
            cfg,
            subagent_actor,
            permission_mode=permission_mode,
            aud=aud,
            scope=scope,
            methods=methods,
            path_prefixes=path_prefixes,
            ttl_seconds=ttl_seconds,
        )

    def active_jti_for_work(self, work_id: str) -> str | None:
        with self._lock:
            matches = [
                lease for lease in self._leases_by_jti.values()
                if not lease.revoking and lease.work_id == work_id
            ]
            if not matches:
                return None
            return max(matches, key=lambda item: item.expires_at).jti

    def tracked_jtis(self) -> set[str]:
        with self._lock:
            return set(self._leases_by_jti.keys())

    def _revoke_lease(self, lease: DelegationLease, *, reason: str, timeout: float | None = None) -> bool:
        try:
            raw = _read_private_file(
                lease.api_key_file,
                limit=MAX_KEY_BYTES,
                label="delegation api_key_file",
            )
            api_key = raw.decode("ascii").strip()
            if not _KEY_RE.fullmatch(api_key):
                return False
            self._post_json(
                url=lease.endpoint + lease.revoke_path,
                api_key_header=lease.api_key_header,
                api_key=api_key,
                extra_headers=lease.extra_headers,
                payload={"jti": lease.jti, "reason": reason},
                timeout=min(lease.timeout_seconds, timeout if timeout is not None else 2.0),
                slot_semaphore=self._revoke_slots,
                wait_for_slot=True,
            )
            return True
        except Exception as exc:  # noqa: BLE001 — best-effort cleanup
            _log.warning("delegation token revocation failed for %s: %s", lease.jti, exc)
            return False

    def release_driver(
        self,
        driver_id: int,
        *,
        revoke_if_last: bool = True,
        blocking: bool = False,
        reason: str = "helios_session_ended",
    ) -> None:
        """Detach a driver from its exact lease generation and cancel any in-flight mint."""
        with self._lock:
            self._inflight_drivers.pop(driver_id, None)
            to_revoke = self._detach_driver_locked(driver_id)
        if not revoke_if_last:
            return
        self._schedule_revoke(to_revoke, reason=reason, blocking=blocking)

    def revoke_all(self, *, timeout: float = 1.5, reason: str = "helios_window_closed") -> int:
        """Invalidate in-flight mints and revoke every active tracked lease generation.

        Uses a bounded worker queue rather than spawning one thread per lease
        and keeps each live lease in ``_leases_by_jti`` until revocation
        actually succeeds, so obligations that fail or outlive the join budget
        are never dropped and remain retryable on a subsequent call.
        """
        now = self._now()
        with self._lock:
            self._epoch += 1
            self._active_by_envelope.clear()
            self._driver_to_jti.clear()
            self._inflight_drivers.clear()
            leases: list[DelegationLease] = []
            for jti, lease in list(self._leases_by_jti.items()):
                if lease.expires_at <= now:
                    self._leases_by_jti.pop(jti, None)
                else:
                    lease.revoking = True
                    lease.ref_drivers.clear()
                    leases.append(lease)
        if not leases:
            return 0

        pending = list(leases)
        pending_lock = threading.Lock()
        revoked_count = 0
        deadline = time.monotonic() + max(0.1, timeout)

        def _worker() -> None:
            nonlocal revoked_count
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                with pending_lock:
                    if not pending:
                        return
                    item = pending.pop()
                if self._complete_revoke(item, reason=reason, timeout=max(0.05, remaining)):
                    with pending_lock:
                        revoked_count += 1

        worker_count = min(len(leases), MAX_CONCURRENT_REVOKE_WORKERS)
        threads = [
            threading.Thread(
                target=_worker,
                name="helios-delegation-shutdown",
                daemon=True,
            )
            for _ in range(worker_count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            wait = max(0.0, deadline - time.monotonic())
            thread.join(timeout=wait)
        with pending_lock:
            return revoked_count
