"""Fail-closed provider ownership resolution."""

from __future__ import annotations

import json
import os

import pytest

from helios.backend.conversation_perms import ConversationPermsStore
from helios.backend import session_providers as providers


class _Owners:
    def __init__(self, *owners: str) -> None:
        self.owners = frozenset(owners)

    def providers_for_session(self, _session_id: str) -> frozenset[str]:
        return self.owners


class _BrokenOwners:
    def providers_for_session(self, _session_id: str) -> frozenset[str]:
        raise OSError("settings store unreadable")


def _transcript(tmp_path, session_id: str, *versions: str):
    path = tmp_path / f"{session_id}.jsonl"
    rows = [
        {"sessionId": session_id, "version": version, "type": "assistant"}
        for version in versions
    ]
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )
    return path


def test_no_evidence_is_unknown():
    resolution = providers.resolve_provider("missing", conversation_store=_Owners())

    assert not resolution.known
    assert not resolution.conflicted
    assert resolution.provider == ""
    assert providers.provider_for("missing") == ""


def test_each_durable_source_can_resolve_one_provider(tmp_path):
    providers.set_provider("from-index", "anthropic")
    assert providers.resolve_provider(
        "from-index", conversation_store=_Owners()
    ).provider == "anthropic"
    assert providers.resolve_provider(
        "from-settings", conversation_store=_Owners("openai")
    ).provider == "openai"
    path = _transcript(tmp_path, "from-transcript", "helios-codex")
    assert providers.resolve_provider(
        "from-transcript", path, conversation_store=_Owners()
    ).provider == "openai"


def test_explicit_anthropic_round_trips_and_forget_returns_unknown():
    providers.set_provider("claude-id", "anthropic")
    providers.reload()
    assert providers.provider_for("claude-id") == "anthropic"

    providers.forget("claude-id")
    providers.reload()
    assert providers.provider_for("claude-id") == ""


def test_explicit_identity_cannot_be_silently_relabelled():
    assert providers.set_provider("stable", "anthropic") is True
    assert providers.set_provider("stable", "openai") is False
    assert providers.provider_for("stable") == "anthropic"


def test_all_agree_is_resolved(tmp_path):
    session_id = "agree"
    providers.set_provider(session_id, "anthropic")
    path = _transcript(tmp_path, session_id, "2.1.17")

    resolution = providers.resolve_provider(
        session_id,
        path,
        conversation_store=_Owners("anthropic"),
    )

    assert resolution.known
    assert resolution.provider == "anthropic"
    assert resolution.sources == ("index", "conversation-settings", "transcript")


def test_any_cross_source_disagreement_is_conflict(tmp_path):
    session_id = "disagree"
    providers.set_provider(session_id, "openai")
    path = _transcript(tmp_path, session_id, "2.1.17")

    resolution = providers.resolve_provider(
        session_id,
        path,
        conversation_store=_Owners("openai"),
    )

    assert resolution.conflicted
    assert not resolution.known
    assert resolution.provider == ""


def test_multiple_or_invalid_conversation_namespaces_conflict():
    both = providers.resolve_provider(
        "collision",
        conversation_store=_Owners("anthropic", "openai"),
    )
    invalid = providers.resolve_provider(
        "invalid",
        conversation_store=_Owners("local-model"),
    )

    assert both.conflicted
    assert invalid.conflicted


def test_invalid_index_claim_conflicts(tmp_path):
    (tmp_path / "session-providers.json").write_text(
        '{"bad": "local-model"}\n',
        encoding="utf-8",
    )
    providers.reload()

    resolution = providers.resolve_provider("bad", conversation_store=_Owners())

    assert resolution.conflicted
    assert resolution.sources == ("index-invalid",)


def test_non_string_index_claim_conflicts(tmp_path):
    (tmp_path / "session-providers.json").write_text(
        '{"bad": 42}\n',
        encoding="utf-8",
    )
    providers.reload()

    resolution = providers.resolve_provider("bad", conversation_store=_Owners())

    assert resolution.conflicted
    assert resolution.sources == ("index-invalid",)


def test_unreadable_conversation_store_conflicts_instead_of_disappearing():
    resolution = providers.resolve_provider(
        "opaque",
        conversation_store=_BrokenOwners(),
    )

    assert resolution.conflicted
    assert resolution.sources == ("conversation-settings-unreadable",)


def test_malformed_or_non_mapping_index_conflicts_for_every_lookup(tmp_path):
    path = tmp_path / "session-providers.json"
    for raw in ("{broken", "[]"):
        path.write_text(raw, encoding="utf-8")
        providers.reload()

        resolution = providers.resolve_provider(
            "otherwise-known",
            conversation_store=_Owners("openai"),
        )

        assert resolution.conflicted
        assert resolution.sources == ("index-unreadable",)


def test_invalid_conversation_record_remains_conflicted_when_index_agrees(tmp_path):
    session_id = "invalid-settings"
    providers.set_provider(session_id, "openai")
    path = tmp_path / "conversation-perms.json"
    path.write_text(
        json.dumps(
            {
                "openai": {
                    session_id: {"permission_mode": "future-mode"},
                }
            }
        ),
        encoding="utf-8",
    )

    resolution = providers.resolve_provider(
        session_id,
        conversation_store=ConversationPermsStore(path),
    )

    assert resolution.conflicted
    assert resolution.sources == ("conversation-settings-conflict",)


def test_corrupt_conversation_namespace_conflicts_for_every_lookup(tmp_path):
    path = tmp_path / "conversation-perms.json"
    path.write_text(json.dumps({"openai": ["unknown-ids"]}), encoding="utf-8")

    resolution = providers.resolve_provider(
        "otherwise-known",
        conversation_store=ConversationPermsStore(path),
    )

    assert resolution.conflicted
    assert resolution.sources == ("conversation-settings-conflict",)


def test_malformed_conversation_file_conflicts_for_every_lookup(tmp_path):
    path = tmp_path / "conversation-perms.json"
    path.write_text("{broken", encoding="utf-8")

    resolution = providers.resolve_provider(
        "otherwise-known",
        conversation_store=ConversationPermsStore(path),
    )

    assert resolution.conflicted
    assert resolution.sources == ("conversation-settings-conflict",)


def test_transcript_mixed_markers_and_mismatched_id_conflict(tmp_path):
    mixed = _transcript(tmp_path, "mixed", "helios-codex", "2.1.17")
    wrong = tmp_path / "wrong.jsonl"
    wrong.write_text(
        json.dumps({"sessionId": "someone-else", "version": "2.1.17"}) + "\n",
        encoding="utf-8",
    )

    assert providers.resolve_provider(
        "mixed", mixed, conversation_store=_Owners()
    ).conflicted
    assert providers.resolve_provider(
        "wrong", wrong, conversation_store=_Owners()
    ).conflicted


def test_arbitrary_or_unowned_version_marker_is_not_claude(tmp_path):
    path = tmp_path / "arbitrary.jsonl"
    path.write_text(
        json.dumps({"sessionId": "arbitrary", "version": "my-app"})
        + "\n"
        + json.dumps({"version": "2.1.17"})
        + "\n",
        encoding="utf-8",
    )

    resolution = providers.resolve_provider(
        "arbitrary", path, conversation_store=_Owners()
    )

    assert not resolution.known
    assert not resolution.conflicted


def test_transcript_resolution_is_read_only(tmp_path):
    path = _transcript(tmp_path, "pure", "helios-codex")
    index = tmp_path / "session-providers.json"

    assert providers.resolve_provider(
        "pure", path, conversation_store=_Owners()
    ).provider == "openai"
    assert not index.exists()


def test_transcript_cache_invalidates_when_file_image_changes(tmp_path):
    session_id = "rewritten"
    path = _transcript(tmp_path, session_id, "2.1.17")
    assert providers.resolve_provider(
        session_id,
        path,
        conversation_store=_Owners(),
    ).provider == "anthropic"

    path = _transcript(tmp_path, session_id, "helios-codex")
    resolution = providers.resolve_provider(
        session_id,
        path,
        conversation_store=_Owners(),
    )

    assert resolution.known
    assert resolution.provider == "openai"


def _look(path):
    return providers.resolve_provider(path.stem, path, conversation_store=_Owners())


def _record(session_id: str, version: str, **more) -> str:
    record = {"sessionId": session_id, "version": version, **more}
    return json.dumps(record, ensure_ascii=False) + "\n"


@pytest.fixture
def parsed(monkeypatch):
    """The transcript lines that are parsed from here on."""
    lines: list[str] = []
    loads = json.loads

    def spy(text, *args, **kwargs):
        lines.append(text)
        return loads(text, *args, **kwargs)

    monkeypatch.setattr(providers.json, "loads", spy)
    return lines


def test_a_growing_chat_is_read_only_where_it_grew(tmp_path, parsed):
    path = _transcript(tmp_path, "growing", *["2.1.17"] * 50)
    assert _look(path).provider == "anthropic"
    assert len(parsed) == 50
    for number in range(3):
        parsed.clear()
        with path.open("a", encoding="utf-8") as handle:
            handle.write(_record("growing", "2.1.17", number=number))
        assert _look(path).provider == "anthropic"
        assert [json.JSONDecoder().decode(line)["number"] for line in parsed] == [number]
    parsed.clear()
    assert _look(path).provider == "anthropic" and not parsed


@pytest.mark.parametrize("line", (
    _record("growing", "helios-codex"),
    _record("someone-else", "2.1.17"),
))
def test_a_conflict_in_a_later_line_is_seen_and_stays(tmp_path, line):
    path = _transcript(tmp_path, "growing", "2.1.17", "2.1.17")
    assert _look(path).known
    for more in (line, _record("growing", "2.1.17")):
        with path.open("a", encoding="utf-8") as handle:
            handle.write(more)
        assert _look(path).conflicted


def test_a_line_that_is_still_being_written_counts_once_it_is_whole(tmp_path):
    path = _transcript(tmp_path, "growing", "2.1.17")
    line = _record("someone-else", "2.1.17", text="Grüße")
    raw = line.encode("utf-8")
    middle = raw.index("ü".encode()) + 1  # half of a character
    for part, conflicted in ((raw[:middle], False), (raw[middle:-1], True), (raw[-1:], True)):
        with path.open("ab") as handle:
            handle.write(part)
        assert _look(path).conflicted is conflicted


def test_a_line_that_is_no_record_is_skipped(tmp_path):
    path = _transcript(tmp_path, "odd", "2.1.17")
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"sessionId": "odd"\n["version"]\n{"version": ' + "[" * 200_000 + "\n")
    assert _look(path).provider == "anthropic"


def test_a_replaced_or_rewritten_chat_is_read_from_its_start(tmp_path):
    path = _transcript(tmp_path, "rewritten", *["2.1.17"] * 4)
    same_end = _record("rewritten", "2.1.17", text="x" * 2000)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(same_end)
    assert _look(path).provider == "anthropic"

    # Another file with this name, longer and with the same end.
    other = tmp_path / "other"
    other.write_text(
        _record("rewritten", "helios-codex", text="y" * 9000) + same_end, encoding="utf-8"
    )
    os.replace(other, path)
    assert _look(path).conflicted

    # The same file: shorter, then as long as before, then longer.
    path.write_text(_record("rewritten", "helios-kimi"), encoding="utf-8")
    assert _look(path).provider == "kimi"
    path.write_text(_record("rewritten", "helios-muse"), encoding="utf-8")
    os.utime(path, ns=(1, 1))
    assert _look(path).provider == "muse"
    path.write_text(_record("rewritten", "helios-gemini") * 3, encoding="utf-8")
    assert _look(path).provider == "google"


def test_a_chat_that_grows_while_it_is_opened_is_not_read_twice(tmp_path, parsed):
    path = _transcript(tmp_path, "racing", *["2.1.17"] * 20)
    evidence = providers._transcript_evidence(str(path), "racing")
    before = path.stat()
    with path.open("a", encoding="utf-8") as handle:
        handle.write(_record("racing", "2.1.17"))
    assert evidence.look(str(path), "racing", before.st_mtime_ns, before.st_size).known
    assert len(parsed) == 21
    assert _look(path).known and len(parsed) == 21


@pytest.fixture
def start_again(monkeypatch, parsed):
    """Helios ends and starts: only what is on the disk is left."""
    monkeypatch.setattr(providers, "_found", {})
    monkeypatch.setattr(providers, "_SAVE_AFTER", 1)

    def again() -> None:
        providers.save_evidence()
        providers._transcript_evidence.cache_clear()
        monkeypatch.setattr(providers, "_found", None)
        parsed.clear()

    yield again
    providers._transcript_evidence.cache_clear()


def _records(parsed) -> int:
    return sum(line.startswith('{"sessionId"') for line in parsed)


def test_a_new_start_reads_only_what_a_chat_gained(tmp_path, parsed, start_again):
    path = _transcript(tmp_path, "growing", *["2.1.17"] * 50)
    assert _look(path).provider == "anthropic" and _records(parsed) == 50
    start_again()
    assert _look(path).provider == "anthropic" and _records(parsed) == 0
    with path.open("a", encoding="utf-8") as handle:
        handle.write(_record("growing", "2.1.17"))
    assert _look(path).provider == "anthropic" and _records(parsed) == 1
    start_again()
    with path.open("a", encoding="utf-8") as handle:
        handle.write(_record("growing", "helios-codex"))
    assert _look(path).conflicted and _records(parsed) == 1
    start_again()
    assert _look(path).conflicted and _records(parsed) == 0


def test_a_new_start_does_not_trust_a_changed_chat_or_a_damaged_note(tmp_path, parsed, start_again):
    path = _transcript(tmp_path, "rewritten", *["2.1.17"] * 4)
    assert _look(path).provider == "anthropic"
    start_again()
    _transcript(tmp_path, "rewritten", *["helios-gemini"] * 5)
    assert _look(path).provider == "google" and _records(parsed) == 5
    start_again()
    note = providers.state_dir() / "transcript-evidence.json"
    saved = json.loads(note.read_text(encoding="utf-8"))
    for damaged in ("", "[]", '{"markers": []}', json.dumps({**saved, "markers": ["older"]}),
                    json.dumps({**saved, "chats": [["path", "session", [1, 2], "x"]]})):
        start_again()
        note.write_text(damaged, encoding="utf-8")
        assert _look(path).provider == "google" and _records(parsed) == 5, damaged


def test_small_changes_are_not_worth_a_note(tmp_path, monkeypatch):
    monkeypatch.setattr(providers, "_unsaved", 0)
    assert _look(_transcript(tmp_path, "small", "2.1.17")).known
    providers.save_evidence()
    assert not (providers.state_dir() / "transcript-evidence.json").exists()


def test_a_chat_that_cannot_be_read_is_unknown_until_it_can(tmp_path, monkeypatch):
    path = _transcript(tmp_path, "unreadable", "2.1.17")
    with monkeypatch.context() as patch:
        patch.setattr("builtins.open", _refuse)
        assert _look(path) == providers.ProviderResolution()
    assert _look(path).provider == "anthropic"


def _refuse(*_args, **_kwargs):
    raise PermissionError("not now")


def test_chip_style_never_claims_ownership_without_evidence():
    """The mapping is where a wrong branch silently mislabels a session."""
    assert providers.chip_style(None)[0] == "…"
    assert providers.chip_style(providers.ProviderResolution())[0] == "Unknown"
    assert (
        providers.chip_style(providers.ProviderResolution(conflicted=True))[0]
        == "Conflict"
    )

    known = {
        "openai": ("GPT", "helios-provider-gpt"),
        "openrouter": ("OR", "helios-provider-openrouter"),
        "google": ("Gemini", "helios-provider-gemini"),
        "anthropic": ("Claude", "helios-provider-claude"),
        "muse": ("Muse", "helios-provider-muse"),
    }
    for provider, (label, css) in known.items():
        resolution = providers.ProviderResolution(
            provider=provider, sources=("index",)
        )
        assert resolution.known, provider
        assert providers.chip_style(resolution)[:2] == (label, css)

    # Each state gets its own label, so no two can be confused on the row.
    labels = [
        providers.chip_style(r)[0]
        for r in (
            None,
            providers.ProviderResolution(),
            providers.ProviderResolution(conflicted=True),
            *(
                providers.ProviderResolution(provider=p, sources=("index",))
                for p in known
            ),
        )
    ]
    assert len(set(labels)) == len(labels)


def test_an_unrecognised_known_provider_never_claims_claude(monkeypatch) -> None:
    """`known` is not "is Anthropic".

    It only means the provider is in _KNOWN_PROVIDERS and unconflicted, so a
    Claude branch reached by FALLTHROUGH asserts Anthropic ownership for any
    known value that is not OpenAI or OpenRouter. Unreachable today -- the set
    holds exactly the three -- so the fourth provider has to be simulated, which
    is precisely the scenario: the day someone adds one, the chip must not
    silently label it Claude. The alternative to this monkeypatch is shipping a
    branch nothing can exercise.
    """
    monkeypatch.setattr(
        providers, "_KNOWN_PROVIDERS",
        frozenset(providers._KNOWN_PROVIDERS | {"some-future-provider"}),
    )
    resolution = providers.ProviderResolution(
        provider="some-future-provider", sources=("index",)
    )
    assert resolution.known, "precondition: the simulated provider must be known"

    label, css, _tooltip = providers.chip_style(resolution)

    assert (label, css) != ("Claude", "helios-provider-claude"), (
        "an unrecognised known provider claimed Anthropic ownership"
    )


def test_google_transcript_and_helper(tmp_path):
    providers.set_provider("gem-sess", "google")
    assert providers.is_google("gem-sess") is True
    assert providers.is_openai("gem-sess") is False
    assert providers.is_openrouter("gem-sess") is False

    path = _transcript(tmp_path, "gemini-session", "helios-gemini")
    res = providers.resolve_provider("gemini-session", path, conversation_store=_Owners())
    assert res.known is True
    assert res.provider == "google"
