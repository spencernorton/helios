"""Tests for opt-in scoped delegation token brokering, offline attenuation, and redaction.

All tokens and signing keys are generated dynamically at runtime so no static
credential literals appear in the repository.
"""

from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from helios.backend import delegation_broker as db
from helios.backend.process.env_scrub import names_to_scrub, scrubbed_child_env
from helios.backend.process.openrouter_tools import execute_tool
from helios.backend.sensitive_text import REDACTED, scrub_sensitive


def _sign_root_token(
    signing_key: bytes,
    *,
    prefix: str = "dt_v1",
    jti: str | None = None,
    actor: str = "helios:anthropic",
    aud: list[str] | None = None,
    scope: list[str] | None = None,
    methods: list[str] | None = None,
    path_prefixes: list[str] | None = None,
    exp: int | None = None,
) -> tuple[str, str, int]:
    now = int(time.time())
    token_jti = jti or f"dt_{secrets.token_hex(8)}"
    token_exp = exp if exp is not None else now + 900
    root: dict[str, Any] = {
        "jti": token_jti,
        "iat": now,
        "exp": token_exp,
        "actor": actor,
        "act_chain": [actor],
        "aud": sorted(aud or ["service-a", "service-b"]),
        "scope": sorted(scope or ["service-a:read", "service-a:write", "service-b:read"]),
    }
    if methods is not None:
        root["methods"] = sorted(m.upper() for m in methods)
    if path_prefixes is not None:
        root["path_prefixes"] = sorted(path_prefixes)
    raw_root = db._canonical_json(root)
    raw_caveats = db._canonical_json([])
    tag = hmac.new(
        signing_key,
        db.root_domain_for(prefix) + raw_root,
        hashlib.sha256,
    ).digest()
    token = (
        f"{prefix}.{db._b64u_encode(raw_root)}."
        f"{db._b64u_encode(raw_caveats)}.{db._b64u_encode(tag)}"
    )
    return token, token_jti, token_exp


class _FakeStsServer:
    """Loopback stub implementing /sts/token, /sts/revoke, and /redirect."""

    def __init__(self, *, expected_key: str, key_header: str = "X-API-Key", prefix: str = "dt_v1") -> None:
        self.expected_key = expected_key
        self.key_header = key_header
        self.prefix = prefix
        self.signing_key = secrets.token_bytes(32)
        self.mint_requests: list[dict[str, Any]] = []
        self.revoke_requests: list[dict[str, Any]] = []
        self.seen_headers: list[dict[str, str]] = []
        self.fail_mint_status: int | None = None
        self.mint_delay_seconds: float = 0.0
        self.tamper_mint_response: Any = None

        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                return json.loads(raw.decode("utf-8"))

            def _send_json(self, status: int, body: dict[str, Any]) -> None:
                encoded = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(encoded)

            def do_POST(self) -> None:  # noqa: N802
                parent.seen_headers.append({k.lower(): v for k, v in self.headers.items()})
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{parent.port}/sts/token")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.headers.get(parent.key_header) != parent.expected_key:
                    self._send_json(401, {"error": "unauthorized"})
                    return
                payload = self._read_json()
                if self.path == "/sts/token":
                    if parent.mint_delay_seconds > 0:
                        time.sleep(parent.mint_delay_seconds)
                    if parent.fail_mint_status is not None:
                        self._send_json(parent.fail_mint_status, {"error": "forced"})
                        return
                    parent.mint_requests.append(payload)
                    ttl = int(payload.get("ttl_seconds", 900))
                    token, jti, exp = _sign_root_token(
                        parent.signing_key,
                        prefix=parent.prefix,
                        actor=str(payload.get("actor", "helios:session")),
                        aud=payload.get("aud"),
                        scope=payload.get("scope"),
                        methods=payload.get("methods"),
                        path_prefixes=payload.get("path_prefixes"),
                        exp=int(time.time()) + ttl,
                    )
                    resp = {"token": token, "jti": jti, "exp": exp}
                    if callable(parent.tamper_mint_response):
                        resp = parent.tamper_mint_response(resp, payload, parent.signing_key)
                    self._send_json(201, resp)
                    return
                if self.path == "/sts/revoke":
                    parent.revoke_requests.append(payload)
                    self._send_json(200, {"revoked": True, "jti": payload.get("jti")})
                    return
                self._send_json(404, {"error": "not_found"})

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


def _write_private_file(path: Path, text: str, mode: int = 0o600) -> Path:
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)
    return path


def _make_config(
    tmp_path: Path,
    *,
    endpoint: str,
    api_key: str,
    overrides: dict[str, Any] | None = None,
) -> Path:
    key_file = _write_private_file(tmp_path / "sts.key", api_key + "\n")
    cfg: dict[str, Any] = {
        "version": 1,
        "enabled": True,
        "endpoint": endpoint,
        "allow_loopback_http": True,
        "api_key_file": str(key_file),
        "api_key_header": "X-API-Key",
        "token_env": "HELIOS_DELEGATION_TOKEN",
        "token_prefix": "dt_v1",
        "default_aud": ["service-a", "service-b"],
        "default_scope": ["service-a:read", "service-a:write", "service-b:read"],
        "default_methods": ["GET", "POST"],
        "default_ttl_seconds": 900,
        "subagent_ttl_seconds": 300,
        "subagent_methods": ["GET"],
        "subagent_scope": ["service-a:read", "service-b:read"],
        "trust_tier": "operator",
        "timeout_seconds": 2.0,
    }
    if overrides:
        cfg.update(overrides)
    return _write_private_file(tmp_path / "delegation.json", json.dumps(cfg))


# ── config & hygiene tests ─────────────────────────────────────────────────


def test_unconfigured_broker_is_noop(tmp_path: Path) -> None:
    broker = db.DelegationBroker(config_path=tmp_path / "missing.json")
    assert db.load_config(tmp_path / "missing.json") is None
    assert broker.acquire_env_for_driver(1, work_id="wrk_1", provider="anthropic") == {}
    assert broker.revoke_all() == 0


def test_disabled_config_is_noop(tmp_path: Path) -> None:
    cfg_path = _make_config(
        tmp_path,
        endpoint="https://api.example.test",
        api_key=secrets.token_urlsafe(24),
        overrides={"enabled": False, "allow_loopback_http": False},
    )
    assert db.load_config(cfg_path) is None


def test_config_rejects_insecure_permissions_symlinks_and_bad_settings(tmp_path: Path) -> None:
    key = secrets.token_urlsafe(24)

    # World-readable config file
    cfg_path = _make_config(
        tmp_path,
        endpoint="https://api.example.test",
        api_key=key,
        overrides={"allow_loopback_http": False},
    )
    if os.name == "posix":
        os.chmod(cfg_path, 0o644)
        with pytest.raises(db.DelegationConfigError, match="chmod 600"):
            db.load_config(cfg_path)

    # Symlink config file
    os.chmod(cfg_path, 0o600)
    link_path = tmp_path / "link.json"
    link_path.symlink_to(cfg_path)
    with pytest.raises(db.DelegationConfigError, match="symlink"):
        db.load_config(link_path)

    # Plain HTTP non-loopback endpoint rejected even with allow_loopback_http
    bad_http = _make_config(
        tmp_path,
        endpoint="http://api.example.test",
        api_key=key,
    )
    with pytest.raises(db.DelegationConfigError, match="https"):
        db.load_config(bad_http)

    # Wildcard audience/scope rejected
    bad_wild = _make_config(
        tmp_path,
        endpoint="https://api.example.test",
        api_key=key,
        overrides={"default_aud": ["*"], "allow_loopback_http": False},
    )
    with pytest.raises(db.DelegationConfigError):
        db.load_config(bad_wild)

    # Non-credential token_env rejected (would evade env_scrub)
    bad_env = _make_config(
        tmp_path,
        endpoint="https://api.example.test",
        api_key=key,
        overrides={"token_env": "MY_PLAIN_VAR", "allow_loopback_http": False},
    )
    with pytest.raises(db.DelegationConfigError, match="credential-shaped"):
        db.load_config(bad_env)

    # Reserved provider auth env rejected
    bad_reserved = _make_config(
        tmp_path,
        endpoint="https://api.example.test",
        api_key=key,
        overrides={"token_env": "ANTHROPIC_API_KEY", "allow_loopback_http": False},
    )
    with pytest.raises(db.DelegationConfigError, match="reserved"):
        db.load_config(bad_reserved)

    # World-readable api_key_file rejected when read
    good_cfg_path = _make_config(
        tmp_path,
        endpoint="https://api.example.test",
        api_key=key,
        overrides={"allow_loopback_http": False},
    )
    cfg = db.load_config(good_cfg_path)
    assert cfg is not None
    if os.name == "posix":
        os.chmod(cfg.api_key_file, 0o644)
        with pytest.raises(db.DelegationConfigError, match="chmod 600"):
            cfg.read_api_key()


def test_state_dir_and_env_scrub_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    alt = tmp_path / "custom-state"
    monkeypatch.setenv("HELIOS_STATE_DIR", str(alt))
    assert db.CONFIG_PATH == alt / "delegation.json"

    dropped = names_to_scrub(["HELIOS_DELEGATION_CONFIG", "HELIOS_DELEGATION_TOKEN", "PATH"])
    assert "HELIOS_DELEGATION_CONFIG" in dropped
    assert "HELIOS_DELEGATION_TOKEN" in dropped
    assert "PATH" not in dropped
    child = scrubbed_child_env(
        {
            "PATH": "/usr/bin",
            "HELIOS_DELEGATION_CONFIG": str(alt / "delegation.json"),
            "HELIOS_DELEGATION_TOKEN": "stale",
        }
    )
    assert "HELIOS_DELEGATION_CONFIG" not in child
    assert "HELIOS_DELEGATION_TOKEN" not in child


# ── offline monotonic HMAC attenuation tests ───────────────────────────────


def test_offline_attenuation_chain_verifies_and_enforces_monotonicity() -> None:
    signing_key = secrets.token_bytes(32)
    now = int(time.time())
    root_tok, jti, root_exp = _sign_root_token(
        signing_key,
        prefix="acme_dt_v1",
        aud=["service-a", "service-b"],
        scope=["service-a:read", "service-a:write", "service-b:read"],
        methods=["GET", "POST"],
        path_prefixes=["/api/items", "/api/status"],
        exp=now + 900,
    )

    verified_root = db.verify_token_chain(root_tok, signing_key, now=now)
    assert verified_root.jti == jti
    assert verified_root.act_chain == ("helios:anthropic",)

    hop1 = db.attenuate_token(
        root_tok,
        act_sub="subagent:scout",
        aud=["service-a"],
        scope=["service-a:read"],
        methods=["GET"],
        path_prefixes=["/api/items/public"],
        ttl_seconds=300,
        now=now,
    )
    v1 = db.verify_token_chain(hop1, signing_key, now=now)
    assert v1.jti == jti
    assert v1.effective_aud == ("service-a",)
    assert v1.effective_scope == ("service-a:read",)
    assert v1.effective_methods == ("GET",)
    assert v1.effective_path_prefixes == ("/api/items/public",)
    assert v1.effective_exp == now + 300
    assert v1.act_chain == ("helios:anthropic", "subagent:scout")

    hop2 = db.attenuate_token(
        hop1,
        act_sub="subagent:reader",
        path_prefixes=["/api/items/public/v2"],
        ttl_seconds=120,
        now=now,
    )
    v2 = db.verify_token_chain(hop2, signing_key, now=now)
    assert v2.act_chain == ("helios:anthropic", "subagent:scout", "subagent:reader")
    assert v2.effective_exp == now + 120

    # RFC 8693 nested root.act.sub claim also populates act_chain
    rfc_root = {
        "jti": f"dt_{secrets.token_hex(8)}",
        "iat": now,
        "exp": now + 600,
        "act": {"sub": "helios:anthropic", "host": "workstation"},
        "aud": ["service-a"],
        "scope": ["service-a:read"],
    }
    raw_rfc = db._canonical_json(rfc_root)
    rfc_tag = hmac.new(signing_key, db.root_domain_for("dt_v1") + raw_rfc, hashlib.sha256).digest()
    rfc_tok = f"dt_v1.{db._b64u_encode(raw_rfc)}.{db._b64u_encode(b'[]')}.{db._b64u_encode(rfc_tag)}"
    rfc_child = db.attenuate_token(rfc_tok, act_sub="subagent:rfc", now=now)
    assert db.verify_token_chain(rfc_child, signing_key, now=now).act_chain == (
        "helios:anthropic",
        "subagent:rfc",
    )

    # Widening attempts must fail closed
    with pytest.raises(db.DelegationError, match="audience"):
        db.attenuate_token(hop1, aud=["service-b"], now=now)
    with pytest.raises(db.DelegationError, match="scope"):
        db.attenuate_token(hop1, scope=["service-a:write"], now=now)
    with pytest.raises(db.DelegationError, match="methods"):
        db.attenuate_token(hop1, methods=["POST"], now=now)
    with pytest.raises(db.DelegationError, match="path prefixes"):
        db.attenuate_token(hop1, path_prefixes=["/api/items/public-evil"], now=now)
    with pytest.raises(db.DelegationError, match="expiry"):
        db.attenuate_token(hop1, exp=root_exp, now=now)

    # Tampered signature fails verification
    parts = hop1.split(".")
    bad_tag = db._b64u_encode(bytes([b ^ 0xFF for b in db._b64u_decode(parts[3])]))
    with pytest.raises(db.DelegationError, match="signature"):
        db.verify_token_chain(f"{parts[0]}.{parts[1]}.{parts[2]}.{bad_tag}", signing_key, now=now)

    # Max caveat depth enforced
    cur = root_tok
    for i in range(db.MAX_CAVEAT_HOPS):
        cur = db.attenuate_token(cur, act_sub=f"hop:{i}", now=now)
    with pytest.raises(db.DelegationError, match="maximum"):
        db.attenuate_token(cur, act_sub="hop:overflow", now=now)


# ── broker lifecycle tests against loopback stub STS ───────────────────────


def test_broker_mint_reuse_subagent_attenuate_and_revoke(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path, hostname="workstation-test")

        # Driver 1 mints a lease for wrk_alpha
        env1 = broker.acquire_env_for_driver(
            101,
            work_id="wrk_alpha",
            provider="anthropic",
            permission_mode="default",
        )
        assert list(env1) == ["HELIOS_DELEGATION_TOKEN"]
        tok1 = env1["HELIOS_DELEGATION_TOKEN"]
        assert api_key not in tok1
        assert len(sts.mint_requests) == 1
        assert sts.mint_requests[0]["work_id"] == "wrk_alpha"
        assert sts.mint_requests[0]["actor"] == "helios:anthropic"
        parsed1 = db.verify_token_chain(tok1, sts.signing_key)

        # Driver 2 in the same Work reuses the active lease without a second mint
        env2 = broker.acquire_env_for_driver(
            102,
            work_id="wrk_alpha",
            provider="google",
            permission_mode="default",
        )
        assert env2["HELIOS_DELEGATION_TOKEN"] == tok1
        assert len(sts.mint_requests) == 1

        # Subagent derives an offline-narrowed token with zero extra mints
        sub_env = broker.acquire_env_for_driver(
            103,
            work_id="wrk_child",
            parent_work_id="wrk_alpha",
            subagent_actor="subagent:verifier",
            provider="google",
            aud=["service-a"],
        )
        assert len(sts.mint_requests) == 1
        sub_tok = sub_env["HELIOS_DELEGATION_TOKEN"]
        assert sub_tok != tok1
        parsed_sub = db.verify_token_chain(sub_tok, sts.signing_key)
        assert parsed_sub.jti == parsed1.jti
        assert parsed_sub.effective_aud == ("service-a",)
        assert parsed_sub.effective_scope == ("service-a:read", "service-b:read")
        assert parsed_sub.effective_methods == ("GET",)
        assert parsed_sub.act_chain == ("helios:anthropic", "subagent:verifier")

        # Releasing parent drivers while subagent is active must keep the lease alive
        broker.release_driver(101, blocking=True)
        broker.release_driver(102, blocking=True)
        assert sts.revoke_requests == []

        # Releasing the last holder revokes the JTI immediately
        broker.release_driver(103, blocking=True)
        assert len(sts.revoke_requests) == 1
        assert sts.revoke_requests[0]["jti"] == parsed1.jti
    finally:
        sts.close()


def test_broker_plan_mode_clamps_to_read_only_and_child_never_escalates(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)

        plan_env = broker.acquire_env_for_driver(
            201,
            work_id="wrk_plan",
            provider="anthropic",
            permission_mode="plan",
        )
        assert "HELIOS_DELEGATION_TOKEN" in plan_env
        req = sts.mint_requests[-1]
        assert req["methods"] == ["GET"]
        assert req["scope"] == ["service-a:read", "service-b:read"]

        # Subagent whose parent has no lease gets {} and never mints a fresh root token
        orphan_child = broker.acquire_env_for_driver(
            202,
            work_id="wrk_orphan",
            parent_work_id="wrk_nonexistent",
            provider="anthropic",
        )
        assert orphan_child == {}
        assert len(sts.mint_requests) == 1

        # Window close revokes remaining active lease
        assert broker.revoke_all(timeout=1.5) == 1
        assert len(sts.revoke_requests) == 1
    finally:
        sts.close()


def test_broker_plan_mode_omits_token_when_only_write_scopes_configured(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(
            tmp_path,
            endpoint=sts.url,
            api_key=api_key,
            overrides={
                "default_scope": ["service-a:write"],
                "subagent_scope": ["service-a:write"],
            },
        )
        broker = db.DelegationBroker(config_path=cfg_path)
        assert (
            broker.acquire_env_for_driver(
                301,
                work_id="wrk_write_only",
                provider="anthropic",
                permission_mode="plan",
            )
            == {}
        )
        assert sts.mint_requests == []
    finally:
        sts.close()


def test_broker_refuses_redirects_and_respects_fail_closed(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(
            tmp_path,
            endpoint=sts.url,
            api_key=api_key,
            overrides={"mint_path": "/redirect", "fail_closed": False},
        )
        broker = db.DelegationBroker(config_path=cfg_path)
        assert broker.acquire_env_for_driver(401, work_id="wrk_redir", provider="anthropic") == {}
        assert sts.mint_requests == []

        cfg_strict = _make_config(
            tmp_path,
            endpoint=sts.url,
            api_key=api_key,
            overrides={"mint_path": "/redirect", "fail_closed": True},
        )
        broker_strict = db.DelegationBroker(config_path=cfg_strict)
        with pytest.raises(db.DelegationBrokerError, match="HTTP 302"):
            broker_strict.acquire_env_for_driver(402, work_id="wrk_redir2", provider="anthropic")
        assert sts.mint_requests == []
    finally:
        sts.close()


# ── sensitive_text redaction + OpenRouter Bash env injection ───────────────


def test_sensitive_text_redacts_root_and_attenuated_delegation_tokens() -> None:
    signing_key = secrets.token_bytes(32)
    for prefix in ("dt_v1", "acme_dt_v1"):
        root_tok, _, _ = _sign_root_token(signing_key, prefix=prefix)
        child_tok = db.attenuate_token(root_tok, act_sub="subagent:a", methods=["GET"])
        for tok in (root_tok, child_tok):
            for named_pairs in (True, False):
                scrubbed, hit = scrub_sensitive(f"token output {tok} end", named_pairs=named_pairs)
                assert hit is True
                assert tok not in scrubbed
                assert scrubbed == f"token output {REDACTED} end"

    # Short lookalike and ordinary prose stay intact
    benign = "version dt_v1.short.ab.cd in changelog"
    out, hit = scrub_sensitive(benign)
    assert out == benign
    assert hit is False


def test_openrouter_bash_injects_delegation_env_after_scrubbing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signing_key = secrets.token_bytes(32)
    fresh_tok, _, _ = _sign_root_token(signing_key)
    monkeypatch.setenv("HELIOS_DELEGATION_TOKEN", "stale-parent-token")
    monkeypatch.setenv("UNRELATED_SERVICE_API_KEY", "should-be-scrubbed")

    output, is_error = execute_tool(
        "Bash",
        {"command": 'printf "%s|%s" "${HELIOS_DELEGATION_TOKEN:-}" "${UNRELATED_SERVICE_API_KEY:-}"'},
        cwd=str(tmp_path),
        extra_env={"HELIOS_DELEGATION_TOKEN": fresh_tok},
    )
    assert is_error is False
    assert output == f"{fresh_tok}|\n[exit code 0]"


# ── security-review regression tests ───────────────────────────────────────


def test_config_rejects_unredactable_token_prefix(tmp_path: Path) -> None:
    cfg_path = _make_config(
        tmp_path,
        endpoint="https://api.example.test",
        api_key=secrets.token_urlsafe(24),
        overrides={"token_prefix": "service_v1", "allow_loopback_http": False},
    )
    with pytest.raises(db.DelegationConfigError, match="redactable"):
        db.load_config(cfg_path)


def test_envelope_mismatch_does_not_reuse_broader_lease(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)

        broad = broker.acquire_env_for_driver(
            501,
            work_id="wrk_env",
            provider="anthropic",
            scope=["service-a:read", "service-a:write"],
        )
        narrow = broker.acquire_env_for_driver(
            502,
            work_id="wrk_env",
            provider="anthropic",
            scope=["service-a:read"],
            methods=["GET"],
        )
        assert len(sts.mint_requests) == 2
        assert broad["HELIOS_DELEGATION_TOKEN"] != narrow["HELIOS_DELEGATION_TOKEN"]
        parsed_narrow = db.verify_token_chain(narrow["HELIOS_DELEGATION_TOKEN"], sts.signing_key)
        assert parsed_narrow.effective_scope == ("service-a:read",)
        assert parsed_narrow.effective_methods == ("GET",)
        assert broker.revoke_all(timeout=1.5) == 2
        assert len(sts.revoke_requests) == 2
    finally:
        sts.close()


def test_refresh_tracks_both_generations_and_rebind_detaches_prior_lease(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(
            tmp_path,
            endpoint=sts.url,
            api_key=api_key,
            overrides={"default_ttl_seconds": 120, "subagent_ttl_seconds": 60},
        )
        clock = [int(time.time())]
        broker = db.DelegationBroker(config_path=cfg_path, clock=lambda: clock[0])

        # Generation 1 held by driver 601
        env1 = broker.acquire_env_for_driver(601, work_id="wrk_gen", provider="anthropic")
        jti1 = db.parse_token(env1["HELIOS_DELEGATION_TOKEN"]).jti

        # Advance past refresh margin (expires_at - now < 60, still valid) so driver 602 mints gen 2
        clock[0] += 80
        env2 = broker.acquire_env_for_driver(602, work_id="wrk_gen", provider="anthropic")
        jti2 = db.parse_token(env2["HELIOS_DELEGATION_TOKEN"]).jti
        assert jti1 != jti2
        assert broker.tracked_jtis() == {jti1, jti2}

        # Rebinding driver 601 to a different Work must detach & revoke gen 1 (its sole holder)
        broker.acquire_env_for_driver(601, work_id="wrk_other", provider="anthropic")
        # Give background rebind revoke a brief moment to complete
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not any(r["jti"] == jti1 for r in sts.revoke_requests):
            time.sleep(0.02)
        assert any(r["jti"] == jti1 for r in sts.revoke_requests)

        # Window shutdown revokes both remaining active generations (jti2 + wrk_other)
        assert broker.revoke_all(timeout=1.5) == 2
    finally:
        sts.close()


def test_subagent_attenuation_failure_rolls_back_reservation(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)

        parent_env = broker.acquire_env_for_driver(701, work_id="wrk_parent", provider="anthropic")
        parent_jti = db.parse_token(parent_env["HELIOS_DELEGATION_TOKEN"]).jti

        # Request an impossible audience intersection so attenuation fails
        child_env = broker.acquire_env_for_driver(
            702,
            work_id="wrk_child",
            parent_work_id="wrk_parent",
            aud=["disjoint-service"],
        )
        assert child_env == {}

        # Parent driver release must still revoke immediately (no leaked 702 ref)
        broker.release_driver(701, blocking=True)
        assert [r["jti"] for r in sts.revoke_requests] == [parent_jti]
    finally:
        sts.close()


def test_mint_validation_rejects_broader_or_mismatched_sts_response(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(
            tmp_path,
            endpoint=sts.url,
            api_key=api_key,
            overrides={"fail_closed": True},
        )
        broker = db.DelegationBroker(config_path=cfg_path)

        # Case 1: STS returns a broader scope than requested in Plan mode
        def _widen(resp, _payload, signing_key):
            wide_tok, wide_jti, wide_exp = _sign_root_token(
                signing_key,
                aud=["service-a", "service-b"],
                scope=["service-a:read", "service-a:write"],
                methods=["GET", "POST"],
            )
            return {"token": wide_tok, "jti": wide_jti, "exp": wide_exp}

        sts.tamper_mint_response = _widen
        with pytest.raises(db.DelegationBrokerError, match="broader"):
            broker.acquire_env_for_driver(
                801,
                work_id="wrk_plan_tamper",
                provider="anthropic",
                permission_mode="plan",
            )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(sts.revoke_requests) < 1:
            time.sleep(0.02)
        assert len(sts.revoke_requests) == 1

        # Case 2: STS response jti disagrees with token claim jti
        def _mismatch_jti(resp, _payload, _signing_key):
            return {**resp, "jti": "dt_wrong_jti"}

        sts.tamper_mint_response = _mismatch_jti
        with pytest.raises(db.DelegationBrokerError, match="disagrees"):
            broker.acquire_env_for_driver(802, work_id="wrk_jti_tamper", provider="anthropic")
    finally:
        sts.close()


def test_bounded_cold_wait_does_not_stall_and_revokes_late_orphan_jti(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        sts.mint_delay_seconds = 0.45
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)

        t0 = time.monotonic()
        env = broker.acquire_env_for_driver(
            901,
            work_id="wrk_slow",
            provider="anthropic",
            max_wait_seconds=0.12,
        )
        elapsed = time.monotonic() - t0
        assert env == {}
        assert elapsed < 0.35

        # Wait for slow mint to finish and confirm broker automatically revokes the late orphan JTI
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not sts.revoke_requests:
            time.sleep(0.02)
        assert len(sts.revoke_requests) == 1
        assert broker.tracked_jtis() == set()
    finally:
        sts.close()



def test_prefetch_warms_lease_off_thread_for_instant_acquire(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)
        broker.prefetch_for_work_async(
            work_id="wrk_warm",
            provider="anthropic",
            permission_mode="default",
        )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and broker.active_jti_for_work("wrk_warm") is None:
            time.sleep(0.02)
        assert len(sts.mint_requests) == 1

        # Subsequent acquire hits the warm cache with zero additional mints
        env = broker.acquire_env_for_driver(
            951,
            work_id="wrk_warm",
            provider="anthropic",
            permission_mode="default",
            max_wait_seconds=0.05,
        )
        assert "HELIOS_DELEGATION_TOKEN" in env
        assert len(sts.mint_requests) == 1
        broker.release_driver(951, blocking=True)
        assert len(sts.revoke_requests) == 1
    finally:
        sts.close()


def test_shutdown_invalidates_inflight_mint_and_revokes_result(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        sts.mint_delay_seconds = 0.25
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)

        result_holder: list[dict[str, str]] = []

        def _launch() -> None:
            result_holder.append(
                broker.acquire_env_for_driver(1001, work_id="wrk_race", provider="anthropic")
            )

        t = threading.Thread(target=_launch)
        t.start()
        time.sleep(0.05)
        broker.revoke_all(timeout=1.0)
        t.join(timeout=2.0)

        assert result_holder == [{}]
        assert broker.active_jti_for_work("wrk_race") is None
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (not sts.revoke_requests or broker.tracked_jtis()):
            time.sleep(0.02)
        assert len(sts.revoke_requests) == 1
        assert broker.tracked_jtis() == set()
    finally:
        sts.close()



def test_malformed_mint_response_with_top_level_jti_still_revokes(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(
            tmp_path,
            endpoint=sts.url,
            api_key=api_key,
            overrides={"fail_closed": True},
        )
        broker = db.DelegationBroker(config_path=cfg_path)
        sts.tamper_mint_response = lambda _resp, _payload, _key: {
            "token": "wrong_prefix.broken",
            "jti": "dt_orphan_malformed",
        }
        with pytest.raises(db.DelegationBrokerError):
            broker.acquire_env_for_driver(1002, work_id="wrk_bad_resp", provider="anthropic")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not sts.revoke_requests:
            time.sleep(0.02)
        assert [r["jti"] for r in sts.revoke_requests] == ["dt_orphan_malformed"]
    finally:
        sts.close()


def test_deeply_nested_json_does_not_wedge_single_flight(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)

        # Force _mint_envelope to hit an unexpected RecursionError once; single-flight
        # must still release cleanly so the next acquisition succeeds.
        calls = {"n": 0}
        real_mint = broker._mint_envelope

        def _flaky_mint(**kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RecursionError("simulated nested JSON")
            return real_mint(**kwargs)

        broker._mint_envelope = _flaky_mint  # type: ignore[method-assign]
        assert broker.acquire_env_for_driver(1003, work_id="wrk_rec", provider="anthropic") == {}

        env = broker.acquire_env_for_driver(1003, work_id="wrk_rec", provider="anthropic")
        assert "HELIOS_DELEGATION_TOKEN" in env
        assert broker.revoke_all(timeout=1.5) == 1
    finally:
        sts.close()


def test_deeply_nested_token_payload_falls_back_to_jti_revocation(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(
            tmp_path,
            endpoint=sts.url,
            api_key=api_key,
            overrides={"fail_closed": True},
        )
        broker = db.DelegationBroker(config_path=cfg_path)
        nested = ("[" * 1200) + ("]" * 1200)
        bad_tok = (
            f"dt_v1.{db._b64u_encode(nested.encode('ascii'))}."
            f"{db._b64u_encode(b'[]')}.{db._b64u_encode(b'0' * 32)}"
        )
        sts.tamper_mint_response = lambda _r, _p, _k: {"token": bad_tok, "jti": "dt_nested_tok"}
        with pytest.raises(db.DelegationBrokerError):
            broker.acquire_env_for_driver(1004, work_id="wrk_nested_tok", provider="anthropic")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not sts.revoke_requests:
            time.sleep(0.02)
        assert [r["jti"] for r in sts.revoke_requests] == ["dt_nested_tok"]
    finally:
        sts.close()


def test_slow_drip_connection_close_body_aborts_and_releases_http_slot(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    stop_drip = threading.Event()

    class DripHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            if length > 0:
                self.rfile.read(length)
            body = b'{"token":"x","jti":"dt_drip"}' + (b" " * 200)
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for i in range(len(body)):
                    if stop_drip.is_set():
                        break
                    self.wfile.write(body[i : i + 1])
                    self.wfile.flush()
                    time.sleep(0.04)
            except OSError:
                return

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), DripHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        cfg_path = _make_config(
            tmp_path,
            endpoint=f"http://127.0.0.1:{srv.server_address[1]}",
            api_key=api_key,
            overrides={"timeout_seconds": 0.5, "fail_closed": True},
        )
        broker = db.DelegationBroker(config_path=cfg_path)
        t0 = time.monotonic()
        with pytest.raises(db.DelegationBrokerError):
            broker.acquire_env_for_driver(1005, work_id="wrk_drip", provider="anthropic")
        elapsed = time.monotonic() - t0
        assert elapsed < 1.2

        # Confirm worker released its HTTP concurrency slot promptly
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and broker._http_slots._value < db.MAX_CONCURRENT_HTTP_WORKERS:
            time.sleep(0.02)
        assert broker._http_slots._value == db.MAX_CONCURRENT_HTTP_WORKERS
    finally:
        stop_drip.set()
        srv.shutdown()
        srv.server_close()
        t.join(timeout=2.0)


def test_revoke_all_drains_more_than_worker_cap_without_dropping_revocations(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)
        expected_jtis: set[str] = set()
        for idx in range(12):
            env = broker.acquire_env_for_driver(
                1100 + idx,
                work_id=f"wrk_many_{idx}",
                provider="anthropic",
            )
            expected_jtis.add(db.parse_token(env["HELIOS_DELEGATION_TOKEN"]).jti)
        assert len(expected_jtis) == 12

        revoked = broker.revoke_all(timeout=3.0)
        assert revoked == 12
        assert {r["jti"] for r in sts.revoke_requests} == expected_jtis
        assert broker.tracked_jtis() == set()
    finally:
        sts.close()


def test_revoke_all_retains_obligation_when_failure_lands_after_timeout(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)
        env = broker.acquire_env_for_driver(1201, work_id="wrk_retry_rev", provider="anthropic")
        jti = db.parse_token(env["HELIOS_DELEGATION_TOKEN"]).jti

        real_revoke = broker._revoke_lease
        first_done = threading.Event()
        calls = {"n": 0}

        def _slow_failing_once(lease, *, reason, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                time.sleep(0.25)
                first_done.set()
                return False
            return real_revoke(lease, reason=reason, timeout=timeout)

        broker._revoke_lease = _slow_failing_once  # type: ignore[method-assign]

        # First sweep times out at 0.10s while the worker is still in progress
        assert broker.revoke_all(timeout=0.10) == 0
        assert first_done.wait(timeout=1.0)
        assert jti in broker.tracked_jtis()
        # Revocation-pending lease must NOT be selectable as a subagent parent
        assert broker.active_jti_for_work("wrk_retry_rev") is None
        assert broker.attenuate_for_subagent("wrk_retry_rev", "subagent:late") is None
        assert (
            broker.acquire_env_for_driver(
                1202,
                work_id="wrk_child_late",
                parent_work_id="wrk_retry_rev",
                provider="anthropic",
            )
            == {}
        )

        # Subsequent sweep retries and completes revocation cleanly
        assert broker.revoke_all(timeout=1.5) == 1
        assert broker.tracked_jtis() == set()
        assert [r["jti"] for r in sts.revoke_requests] == [jti]

        # Normal driver release revocation failure also retains obligation for retry
        env2 = broker.acquire_env_for_driver(1203, work_id="wrk_rel_fail", provider="anthropic")
        jti2 = db.parse_token(env2["HELIOS_DELEGATION_TOKEN"]).jti
        calls["n"] = 0
        broker._revoke_lease = lambda lease, *, reason, timeout=None: False  # type: ignore[method-assign]
        broker.release_driver(1203, blocking=True)
        assert jti2 in broker.tracked_jtis()
        assert broker.active_jti_for_work("wrk_rel_fail") is None
        broker._revoke_lease = real_revoke  # type: ignore[method-assign]
        assert broker.revoke_all(timeout=1.5) == 1
        assert broker.tracked_jtis() == set()
    finally:
        sts.close()


def test_driver_release_during_inflight_mint_cancels_and_revokes(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        sts.mint_delay_seconds = 0.25
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)

        holder: list[dict[str, str]] = []
        t = threading.Thread(
            target=lambda: holder.append(
                broker.acquire_env_for_driver(1301, work_id="wrk_drv_race", provider="anthropic")
            )
        )
        t.start()
        time.sleep(0.05)
        broker.release_driver(1301, blocking=True)
        t.join(timeout=2.0)

        assert holder == [{}]
        assert broker.active_jti_for_work("wrk_drv_race") is None
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (not sts.revoke_requests or broker.tracked_jtis()):
            time.sleep(0.02)
        assert len(sts.revoke_requests) == 1
        assert broker.tracked_jtis() == set()
    finally:
        sts.close()


def test_driver_release_during_config_load_cancels_before_mint(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)
        entered = threading.Event()
        resume = threading.Event()
        real_load = broker._safe_load_config

        def _paused_load():
            entered.set()
            resume.wait(timeout=2.0)
            return real_load()

        broker._safe_load_config = _paused_load  # type: ignore[method-assign]
        holder: list[dict[str, str]] = []
        t = threading.Thread(
            target=lambda: holder.append(
                broker.acquire_env_for_driver(1401, work_id="wrk_cfg_race", provider="anthropic")
            )
        )
        t.start()
        assert entered.wait(timeout=1.0)
        broker.release_driver(1401, blocking=True)
        resume.set()
        t.join(timeout=2.0)

        assert holder == [{}]
        assert sts.mint_requests == []
        assert broker.tracked_jtis() == set()
    finally:
        sts.close()


def test_subagent_rollback_does_not_clobber_newer_driver_acquisition(tmp_path: Path) -> None:
    api_key = secrets.token_urlsafe(24)
    sts = _FakeStsServer(expected_key=api_key)
    try:
        cfg_path = _make_config(tmp_path, endpoint=sts.url, api_key=api_key)
        broker = db.DelegationBroker(config_path=cfg_path)
        parent_env = broker.acquire_env_for_driver(1500, work_id="wrk_p", provider="anthropic")
        parent_jti = db.parse_token(parent_env["HELIOS_DELEGATION_TOKEN"]).jti

        entered = threading.Event()
        resume = threading.Event()
        real_derive = broker._derive_subagent_token

        def _paused_failing_derive(*args, **kwargs):
            entered.set()
            resume.wait(timeout=2.0)
            return None

        broker._derive_subagent_token = _paused_failing_derive  # type: ignore[method-assign]
        res_a: list[dict[str, str]] = []
        t = threading.Thread(
            target=lambda: res_a.append(
                broker.acquire_env_for_driver(
                    1501,
                    work_id="wrk_sub",
                    parent_work_id="wrk_p",
                    provider="anthropic",
                )
            )
        )
        t.start()
        assert entered.wait(timeout=1.0)

        # Overlapping acquisition B for the same driver 1501 attaches to wrk_b
        broker._derive_subagent_token = real_derive  # type: ignore[method-assign]
        res_b = broker.acquire_env_for_driver(1501, work_id="wrk_b", provider="anthropic")
        jti_b = db.parse_token(res_b["HELIOS_DELEGATION_TOKEN"]).jti

        # Now let A fail attenuation; A's rollback must NOT detach or revoke B
        resume.set()
        t.join(timeout=2.0)
        assert res_a == [{}]
        assert broker.active_jti_for_work("wrk_b") == jti_b
        assert not any(r["jti"] == jti_b for r in sts.revoke_requests)

        # Releasing 1501 and 1500 revokes both leases cleanly
        broker.release_driver(1501, blocking=True)
        broker.release_driver(1500, blocking=True)
        assert {r["jti"] for r in sts.revoke_requests} == {parent_jti, jti_b}
    finally:
        sts.close()
