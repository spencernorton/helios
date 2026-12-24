"""Helios — native desktop app for Claude Code (and OpenAI Codex)."""

__version__ = "0.132.0"
APP_ID = "dev.norvi.Helios"
APP_NAME = "Helios"

if __import__("sys").platform == "win32":
    from helios import _windows  # noqa: F401
