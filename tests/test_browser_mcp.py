"""The browser pane's MCP server and how each provider is handed it."""

from __future__ import annotations

import json
import sys

import pytest

from helios import browser_mcp
from helios.backend import browser_tools
from helios.browser_mcp import BrowserMcpServer
from helios.desktop import MAC, WINDOWS


@pytest.fixture
def published():
    browser_tools.publish("unix:path=/run/user/1000/bus")
    yield
    browser_tools.publish("")


def _rpc(server, method, params=None, rid=1):
    return server.handle({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})


def test_tools_are_listed_and_calls_forward_with_session_context():
    calls = []

    def call(tool, args):
        calls.append((tool, args))
        return {"ok": True, "tab": "1", "title": "Report", "url": "file:///r.html",
                "status": "loaded", "png_base64": "iVBORw0KGgo="}

    server = BrowserMcpServer(call, token="tok-1")
    init = _rpc(server, "initialize")["result"]
    assert init["serverInfo"]["name"] == "helios_browser" and "browser_open" in init["instructions"]
    names = {tool["name"] for tool in _rpc(server, "tools/list")["result"]["tools"]}
    assert names == browser_tools.TOOL_NAMES

    result = _rpc(server, "tools/call", {"name": "browser_screenshot", "arguments": {"tab": "1"}})["result"]
    assert calls == [("browser_screenshot", {"tab": "1", "_token": "tok-1"})]
    assert result["isError"] is False
    assert json.loads(result["content"][0]["text"])["title"] == "Report"
    assert result["content"][1] == {"type": "image", "data": "iVBORw0KGgo=", "mimeType": "image/png"}


def test_refusals_and_an_unreachable_helios_are_tool_errors_not_crashes():
    def unreachable(_tool, _args):
        raise RuntimeError("The name dev.norvi.Helios was not provided")

    server = BrowserMcpServer(unreachable, token="t")
    result = _rpc(server, "tools/call", {"name": "browser_tabs", "arguments": {}})["result"]
    assert result["isError"] is True and "not reachable" in result["content"][0]["text"]

    server = BrowserMcpServer(lambda *_: {"ok": False, "error": "The person declined access to example.com."},
                              token="t")
    result = _rpc(server, "tools/call", {"name": "browser_read", "arguments": {}})["result"]
    assert result == {"content": [{"type": "text", "text": "The person declined access to example.com."}],
                      "isError": True}
    assert "error" in _rpc(server, "tools/call", {"name": "rm_rf", "arguments": {}})
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_failed_navigation_keeps_the_tab_id_for_retry():
    failure = {"ok": False, "error": "The server returned HTTP 404.", "tab": "1",
               "status": "failed", "url": "http://localhost:8000/missing"}
    server = BrowserMcpServer(lambda *_: failure, token="t")
    result = _rpc(server, "tools/call", {
        "name": "browser_open", "arguments": {"url": failure["url"]},
    })["result"]
    assert result["isError"] is True
    assert json.loads(result["content"][0]["text"]) == failure


def test_nothing_is_injected_until_the_window_publishes_the_pane(published):
    scope = object()
    entry = browser_tools.server_entry("/work/proj", "Muse", scope=scope)
    if MAC or WINDOWS:
        assert [entry["command"], *entry["args"][:2]] == [sys.executable, "-m", "helios.browser_mcp"]
    else:
        assert entry["command"].endswith("helios-browser-mcp")
    assert entry["args"][-4:-1] == ["--bus", "unix:path=/run/user/1000/bus", "--token"]
    # The folder travels as a Helios-issued token, never as a claim.
    assert browser_tools.session_for(entry["args"][-1]) == ("/work/proj", "Muse", scope)
    assert browser_tools.session_for("forged") is None
    assert browser_tools.session_for(["not", "hashable"]) is None
    browser_tools.publish("")
    assert browser_tools.server_entry("/work/proj", "Muse") is None


def test_codex_threads_carry_the_browser_server(published):
    from helios.backend.process.codex_app_contract import build_thread_params

    scope = object()
    params = build_thread_params(
        cwd="/work/proj", model="gpt-6.1-sol", permission_mode="default", browser_scope=scope,
    )
    server = params["config"]["mcp_servers"]["helios_browser"]
    assert browser_tools.session_for(server["args"][-1]) == ("/work/proj", "GPT", scope)
    browser_tools.publish("")
    params = build_thread_params(cwd="/work/proj", model="gpt-6.1-sol", permission_mode="default")
    assert "mcp_servers" not in params["config"]


def test_session_token_is_never_read_as_an_option(published, monkeypatch):
    monkeypatch.setattr(browser_tools.secrets, "token_urlsafe", lambda _size: "-looks-like-an-option")
    tokens = []
    monkeypatch.setattr(browser_mcp, "serve", lambda server: tokens.append(server._token) or 0)
    entry = browser_tools.server_entry("/work/proj", "Kimi")
    assert browser_mcp.main(entry["args"][-4:]) == 0
    assert tokens == [entry["args"][-1]]


def test_interaction_tools_are_advertised():
    from helios.backend.browser_tools import TOOL_NAMES

    assert {"browser_click", "browser_type", "browser_console"} <= TOOL_NAMES


def test_stdio_catalog_does_not_connect_until_a_tool_call(monkeypatch):
    opened = []
    calls = []

    def connect(address):
        opened.append(address)
        def call(tool, arguments):
            calls.append((tool, arguments))
            return {"ok": True, "tabs": []}
        return call

    def probe(server):
        assert _rpc(server, "initialize")["result"]["serverInfo"]["name"] == "helios_browser"
        assert _rpc(server, "tools/list")["result"]["tools"]
        assert opened == []
        for _ in range(2):
            assert not _rpc(server, "tools/call", {"name": "browser_tabs"})["result"]["isError"]
        return 0

    monkeypatch.setattr(browser_mcp, "dbus_caller", connect)
    monkeypatch.setattr(browser_mcp, "serve", probe)
    assert browser_mcp.main(["--bus", "test-bus", "--token", "test-token"]) == 0
    assert opened == ["test-bus"]
    assert calls == [("browser_tabs", {"_token": "test-token"})] * 2


def test_releasing_one_browser_entry_preserves_another_in_the_same_chat(published):
    scope = object()
    first = browser_tools.server_entry("/work", "OpenRouter", scope=scope)
    second = browser_tools.server_entry("/work", "Claude", scope=scope)
    browser_tools.revoke_entry(first)
    assert browser_tools.session_for(first["args"][-1]) is None
    assert browser_tools.session_for(second["args"][-1]) == ("/work", "Claude", scope)
