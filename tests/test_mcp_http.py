"""Tests for the MCP Streamable HTTP transport (keepword/mcp_http.py)
and for model choice (keepword/providers.py).

HTTP tests run an in-process server on localhost only. Provider tests
use a local stub HTTP server for Ollama / endpoint / Claude / Gemini /
OpenAI — no live accounts, no real network, no keys in the repo.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from keepword.mcp_http import (
    create_http_server,
    generate_token,
    get_or_create_token,
    load_token,
)
from keepword.mcp_server import TOOLS
from keepword.models import Todo
from keepword.providers import (
    AnthropicProvider,
    ApiKeyProvider,
    GeminiProvider,
    MockProvider,
    OllamaProvider,
    OpenAIProvider,
    auto_provider,
    get_provider,
    list_endpoint_models,
    list_models,
    list_ollama_models,
    provider_status,
)
from keepword.store import Store


# ------------------------------------------------------------------ helpers
def _post(url, payload, headers=None):
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Accept": "application/json",
                                          **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.headers, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, e.headers, json.loads(body or b"{}")
        except json.JSONDecodeError:
            return e.code, e.headers, {}


def _get(url, headers=None):
    req = urllib.request.Request(url, method="GET", headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.headers, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, e.headers, json.loads(body or b"{}")
        except json.JSONDecodeError:
            return e.code, e.headers, {}


@pytest.fixture
def http_server(tmp_path):
    """A running MCP-over-HTTP server (no auth) with one seeded to-do."""
    store = Store(tmp_path / "store.json")
    store.merge_todos([Todo(id="td_1", title="Send the Q4 report",
                            due="2026-12-18",
                            source_ref="test", reason="test")])
    store.save()
    server = create_http_server(store, host="127.0.0.1", port=0, token="")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base, store
    server.shutdown()
    server.server_close()


@pytest.fixture
def auth_server(tmp_path):
    """Same, but with a bearer token enforced."""
    store = Store(tmp_path / "store.json")
    server = create_http_server(store, host="127.0.0.1", port=0,
                                token="test-token-123")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base
    server.shutdown()
    server.server_close()


# ------------------------------------------------------------- HTTP transport
def test_http_initialize_issues_session(http_server):
    base, _ = http_server
    status, headers, body = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert status == 200
    assert body["result"]["serverInfo"]["name"] == "keepword"
    assert headers.get("Mcp-Session-Id")  # a session is issued


def test_http_tools_list_matches_stdio_registry(http_server):
    base, _ = http_server
    status, _, body = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert status == 200
    names = [t["name"] for t in body["result"]["tools"]]
    assert names == [t["name"] for t in TOOLS]  # same 11 tools, one registry
    assert len(names) == 11


def test_http_tool_call_list_todos(http_server):
    base, _ = http_server
    status, _, body = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "list_todos", "arguments": {"view": "active"}}})
    assert status == 200
    text = body["result"]["content"][0]["text"]
    assert "Send the Q4 report" in text


def test_http_resources_list_and_read(http_server):
    base, _ = http_server
    status, _, body = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 4, "method": "resources/list", "params": {}})
    assert status == 200
    uris = [r["uri"] for r in body["result"]["resources"]]
    assert uris == ["keepword://todos", "keepword://brief"]
    status, _, body = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 5, "method": "resources/read",
        "params": {"uri": "keepword://todos"}})
    assert status == 200
    assert "Send the Q4 report" in body["result"]["contents"][0]["text"]


def test_http_session_header_is_checked(http_server):
    base, _ = http_server
    _, headers, _ = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    session = headers["Mcp-Session-Id"]
    # The issued session works...
    status, _, body = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}},
        headers={"Mcp-Session-Id": session})
    assert status == 200
    assert body["result"] == {}
    # ...an unknown one is rejected.
    status, _, _ = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}},
        headers={"Mcp-Session-Id": "not-a-real-session"})
    assert status == 404


def test_http_notification_gets_202_no_body(http_server):
    base, _ = http_server
    status, _, _ = _post(base + "/mcp", {
        "jsonrpc": "2.0", "method": "notifications/initialized"})
    assert status == 202


def test_http_bad_json_is_400(http_server):
    base, _ = http_server
    status, _, body = _post(base + "/mcp", b"{not json")
    assert status == 400
    assert body["error"]["code"] == -32700


def test_http_unknown_method_is_jsonrpc_error(http_server):
    base, _ = http_server
    status, _, body = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 9, "method": "nope/nothing", "params": {}})
    assert status == 200  # JSON-RPC errors travel inside a 200
    assert body["error"]["code"] == -32601


def test_http_health_and_unknown_paths(http_server):
    base, _ = http_server
    status, _, body = _get(base + "/health")
    assert status == 200 and body["status"] == "ok"
    status, _, _ = _get(base + "/mcp")  # SSE stream: not implemented
    assert status == 405
    status, _, _ = _post(base + "/other", {"jsonrpc": "2.0", "id": 1,
                                           "method": "ping"})
    assert status == 404


def test_http_bearer_token_enforced(auth_server):
    base = auth_server
    # No token -> 401.
    status, _, _ = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}})
    assert status == 401
    # Wrong token -> 401.
    status, _, _ = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}},
        headers={"Authorization": "Bearer wrong"})
    assert status == 401
    # Right token -> 200.
    status, _, body = _post(base + "/mcp", {
        "jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}},
        headers={"Authorization": "Bearer test-token-123"})
    assert status == 200 and body["result"] == {}


def test_token_file_created_once_and_reused(tmp_path):
    path = tmp_path / "mcp_token"
    first = get_or_create_token(path)
    assert first and len(first) >= 32
    assert get_or_create_token(path) == first  # same token on re-read
    assert load_token(env={}, path=path) == first
    assert load_token(env={"KEEPWORD_MCP_TOKEN": "env-wins"},
                      path=path) == "env-wins"
    assert load_token(env={}, path=tmp_path / "missing") is None
    assert generate_token() != generate_token()


# ------------------------------------------------------------ stub HTTP server
@pytest.fixture
def stub_server():
    """A tiny local HTTP server whose routes tests can set.

    Routes: dict[(method, path-without-query)] -> (status, json-dict).
    ``seen`` records the last request's headers/body per path.
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    routes: dict = {}
    seen: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _serve(self, method):
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            seen[path] = {"method": method, "headers": dict(self.headers),
                          "body": body}
            status, payload = routes.get((method, path), (404, {"error": "no route"}))
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._serve("GET")

        def do_POST(self):
            self._serve("POST")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base, routes, seen
    server.shutdown()
    server.server_close()


# ------------------------------------------------------------- model choice
def test_auto_provider_falls_back_to_mock_without_ollama(monkeypatch):
    monkeypatch.delenv("KEEPWORD_OLLAMA_HOST", raising=False)
    provider = auto_provider(host="http://127.0.0.1:1")  # nothing there
    assert isinstance(provider, MockProvider)


def test_get_provider_named_local_model():
    provider = get_provider("ollama:llama3.1")
    assert isinstance(provider, OllamaProvider)
    assert provider.model == "llama3.1"
    assert get_provider("ollama").model == "qwen2.5:3b-instruct"


def test_get_provider_endpoint_alias(monkeypatch):
    monkeypatch.setenv("KEEPWORD_API_KEY", "test-key")
    provider = get_provider("api-key:lmstudio")
    assert isinstance(provider, ApiKeyProvider)
    assert provider.base == "http://localhost:1234/v1"
    with pytest.raises(ValueError, match="Unknown endpoint alias"):
        get_provider("api-key:nope")
    with pytest.raises(ValueError, match="Unknown provider"):
        get_provider("definitely-not-a-provider")


def test_paid_providers_need_their_own_key(monkeypatch):
    for var in ("ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
                "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        get_provider("claude")
    with pytest.raises(ValueError, match="GOOGLE_API_KEY"):
        get_provider("gemini")
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        get_provider("openai")
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider()
    # With the user's own key, construction works — free path unaffected.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert isinstance(get_provider("claude"), AnthropicProvider)
    assert isinstance(get_provider("anthropic"), AnthropicProvider)
    assert isinstance(get_provider("gemini"), GeminiProvider)
    assert isinstance(get_provider("google"), GeminiProvider)
    assert isinstance(get_provider("openai"), OpenAIProvider)


def test_claude_complete_against_stub(stub_server):
    base, routes, seen = stub_server
    routes[("POST", "/v1/messages")] = (200, {
        "content": [{"type": "text", "text": "Hello from Claude"}]})
    provider = AnthropicProvider(api_key="sk-ant-test", base=base)
    assert provider.complete("Hi", system="Be brief.") == "Hello from Claude"
    headers = {k.lower(): v for k, v in seen["/v1/messages"]["headers"].items()}
    assert headers["x-api-key"] == "sk-ant-test"
    assert headers["anthropic-version"] == "2023-06-01"
    body = json.loads(seen["/v1/messages"]["body"])
    assert body["model"] == "claude-sonnet-4-20250514"
    assert body["system"] == "Be brief."


def test_gemini_complete_against_stub(stub_server):
    base, routes, seen = stub_server
    routes[("POST", "/v1beta/models/gemini-2.0-flash:generateContent")] = (
        200, {"candidates": [{"content": {"parts": [
            {"text": "Hello from Gemini"}]}}]})
    provider = GeminiProvider(api_key="google-test", base=base)
    assert provider.complete("Hi") == "Hello from Gemini"


def test_openai_complete_against_stub(stub_server, monkeypatch):
    base, routes, seen = stub_server
    routes[("POST", "/chat/completions")] = (200, {
        "choices": [{"message": {"content": "Hello from OpenAI"}}]})
    provider = OpenAIProvider(api_key="sk-test", base=base)
    assert provider.complete("Hi", system="Be brief.") == "Hello from OpenAI"
    body = json.loads(seen["/chat/completions"]["body"])
    assert body["model"] == "gpt-4o-mini"
    assert body["messages"][0] == {"role": "system", "content": "Be brief."}


def test_list_ollama_models_from_stub(stub_server):
    base, routes, _ = stub_server
    routes[("GET", "/api/tags")] = (200, {"models": [
        {"name": "llama3.1:8b"}, {"name": "qwen2.5:3b-instruct"}]})
    assert list_ollama_models(host=base) == [
        "llama3.1:8b", "qwen2.5:3b-instruct"]
    assert list_ollama_models(host="http://127.0.0.1:1") == []


def test_list_endpoint_models_from_stub(stub_server):
    base, routes, _ = stub_server
    routes[("GET", "/models")] = (200, {"data": [
        {"id": "gpt-4o-mini"}, {"id": "my-local-model"}]})
    assert list_endpoint_models(base=base, api_key="k") == [
        "gpt-4o-mini", "my-local-model"]
    assert list_endpoint_models(base="http://127.0.0.1:1") == []


def test_list_models_combines_sources(stub_server, monkeypatch):
    base, routes, _ = stub_server
    routes[("GET", "/api/tags")] = (200, {"models": [{"name": "llama3.1"}]})
    routes[("GET", "/models")] = (200, {"data": [{"id": "local-llm"}]})
    for var in ("ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
                "OPENAI_API_KEY", "KEEPWORD_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    models = list_models(host=base, base=base)
    by_name = {m["name"]: m for m in models}
    assert by_name["mock"]["source"] == "builtin"
    assert by_name["llama3.1"]["source"] == "local"
    assert by_name["llama3.1"]["provider"] == "ollama:llama3.1"
    assert by_name["local-llm"]["source"] == "endpoint"
    # No keys set: no paid named models are offered.
    assert not any(m["provider"] in ("claude", "gemini", "openai")
                   for m in models)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    models = list_models(host=base, base=base)
    providers = {m["provider"] for m in models}
    assert {"claude", "openai"} <= providers


def test_provider_status_reports_free_vs_keyed(monkeypatch):
    for var in ("ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
                "OPENAI_API_KEY", "KEEPWORD_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    status = provider_status()
    assert status["mock"]["available"] is True
    assert status["mock"]["needs_key"] is False
    assert status["claude"]["available"] is False
    assert status["claude"]["needs_key"] is True
    assert "ANTHROPIC_API_KEY" in status["claude"]["reason"]
    assert status["gemini"]["available"] is False
    assert status["openai"]["available"] is False
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    assert provider_status()["claude"]["available"] is True
