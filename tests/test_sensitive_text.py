"""What an approval shows of a tool's arguments."""

from __future__ import annotations

from helios.backend.sensitive_text import REDACTED, redact_arguments


def test_arguments_hide_secrets_at_any_depth():
    shown = redact_arguments({
        "path": "a.py", "limit": 3, "flag": None, "api-key": "k",
        "calls": [{"headers": {"Authorization": "Bearer abc"}}],
    })
    assert shown == {
        "path": "a.py", "limit": 3, "flag": None, "api-key": REDACTED,
        "calls": [{"headers": {"Authorization": REDACTED}}],
    }


def test_arguments_say_how_much_they_leave_out():
    shown = redact_arguments({"rows": list(range(33)), **{f"k{i}": i for i in range(31)}})
    assert shown["rows"][29:] == [29, "… 3 more not shown"]
    assert len(shown) == 31 and shown["…"] == "2 more not shown"
