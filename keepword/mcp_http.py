"""MCP server over Streamable HTTP (POST /mcp, JSON-RPC 2.0).

Bond's MCP is a remote server (https://app.askbond.ai/api/mcp) behind
OAuth, reachable from Claude / ChatGPT / Cursor / VS Code with one URL.
Keepword's stdio server (mcp_server.py) only reaches clients that can
spawn a local process. This module is the remote half: the SAME tools
and resources, over HTTP, so any MCP client that takes a URL can reach
Keepword — directly on the local network, or publicly through a free
tunnel such as localtunnel or cloudflared.

Transport sharing: there is exactly ONE tool registry — ``MCPServer``
in mcp_server.py (``TOOLS`` + ``handle``). The stdio transport and
this HTTP transport both call ``server.handle(msg)``; no tool logic
is duplicated here, and a tool added to mcp_server.py appears on both
transports automatically.

Auth — honest limits, read this before exposing the port:
- Bearer token auth. The token comes from KEEPWORD_MCP_TOKEN, else a
  token file (~/.keepword/mcp_token, created on first run with mode
  0600), else — if neither is set — the server runs WITHOUT auth and
  only binds 127.0.0.1 by default. Do not put an unauthenticated
  server on a public tunnel.
- Full OAuth2 with a public client (what Bond runs) is OUT OF SCOPE
  for a local free tool: it needs a hosted authorization server, a
  registered client, and an account system Keepword deliberately does
  not have. A bearer token over HTTPS (via the tunnel) is the honest
  equivalent at this scale, and it is what the token is for.

Protocol notes (Streamable HTTP, MCP 2025-03-26 shape):
- POST /mcp with Content-Type: application/json and Accept:
  application/json. One JSON-RPC message per request; the response is
  a single JSON object.
- On ``initialize`` the server issues an ``Mcp-Session-Id`` header.
  A request carrying an unknown session id gets 404; a request with
  no session id is served statelessly (allowed by the spec, and what
  most simple clients do).
- Notifications (no ``id``) get 202 with an empty body.
- GET /mcp (the SSE stream) is not implemented — 405. POST-only is
  enough for every client that sends requests and reads responses.
- GET /health returns {"status": "ok"} for tunnels / uptime checks.
"""
from __future__ import annotations

import json
import os
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from .mcp_server import MCPServer, SERVER_NAME, SERVER_VERSION

DEFAULT_TOKEN_PATH = Path.home() / ".keepword" / "mcp_token"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


# --------------------------------------------------------------------- token
def generate_token() -> str:
    """A fresh random bearer token. Generated locally, never sent."""
    return secrets.token_urlsafe(32)


def get_or_create_token(path: str | Path | None = None) -> str:
    """Read the token file, creating it (mode 0600) when missing."""
    p = Path(path) if path is not None else DEFAULT_TOKEN_PATH
    if p.exists():
        token = p.read_text(encoding="utf-8").strip()
        if token:
            return token
    p.parent.mkdir(parents=True, exist_ok=True)
    token = generate_token()
    p.write_text(token + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return token


def load_token(env: dict | None = None,
               path: str | Path | None = None) -> str | None:
    """The bearer token to enforce, or None for no auth.

    KEEPWORD_MCP_TOKEN wins; otherwise the token file, when it exists.
    When neither is set, the server runs unauthenticated — bind it to
    localhost only (the default) and never put it on a public tunnel.
    """
    env = os.environ if env is None else env
    token = (env.get("KEEPWORD_MCP_TOKEN") or "").strip()
    if token:
        return token
    p = Path(path) if path is not None else DEFAULT_TOKEN_PATH
    if p.exists():
        stored = p.read_text(encoding="utf-8").strip()
        return stored or None
    return None


# -------------------------------------------------------------------- server
class _MCPHttpHandler(BaseHTTPRequestHandler):
    """One handler per request; state lives on the server object."""

    protocol_version = "HTTP/1.1"
    server_version = f"{SERVER_NAME}/{SERVER_VERSION}"

    # -- plumbing ------------------------------------------------------
    def log_message(self, fmt, *args):  # keep stdout clean
        pass

    def _send_json(self, status: int, payload: dict | None,
                   extra_headers: dict | None = None) -> None:
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _check_auth(self) -> bool:
        token = self.server.mcp_token  # type: ignore[attr-defined]
        if not token:
            return True
        auth = self.headers.get("Authorization", "")
        return auth == "Bearer " + token

    # -- routes --------------------------------------------------------
    def do_GET(self):
        if self.path in ("/health", "/health/"):
            self._send_json(200, {"status": "ok", "server": SERVER_NAME,
                                  "version": SERVER_VERSION})
            return
        if self.path == "/mcp" or self.path.startswith("/mcp"):
            # SSE stream not implemented — POST-only server.
            self._send_json(405, {"error": "GET /mcp (SSE) is not supported; "
                                           "use POST /mcp."})
            return
        self._send_json(404, {"error": f"Not found: {self.path}"})

    def do_POST(self):
        if self.path != "/mcp":
            self._send_json(404, {"error": f"Not found: {self.path}"})
            return
        if not self._check_auth():
            self._send_json(401, {"error": "Unauthorized: bad or missing "
                                           "bearer token."})
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            msg = json.loads(raw.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_json(400, {"jsonrpc": "2.0", "id": None,
                                  "error": {"code": -32700,
                                            "message": "Parse error"}})
            return
        if not isinstance(msg, dict):
            self._send_json(400, {"jsonrpc": "2.0", "id": None,
                                  "error": {"code": -32600,
                                            "message": "Invalid Request: "
                                            "expected one JSON-RPC object"}})
            return
        # Session: unknown id -> 404; no id -> served statelessly.
        session_id = self.headers.get("Mcp-Session-Id", "")
        sessions = self.server.mcp_sessions  # type: ignore[attr-defined]
        if session_id and session_id not in sessions:
            self._send_json(404, {"error": f"Unknown session: {session_id}"})
            return
        resp = self.server.mcp.handle(msg)  # type: ignore[attr-defined]
        if resp is None:
            # Notification (no id): accepted, nothing to return.
            self._send_json(202, None)
            return
        headers: dict[str, str] = {}
        if msg.get("method") == "initialize":
            new_session = str(uuid4())
            sessions.add(new_session)
            headers["Mcp-Session-Id"] = new_session
        self._send_json(200, resp, headers)


def create_http_server(store, host: str = DEFAULT_HOST,
                       port: int = 0, token: str | None = None,
                       provider_name: str = "mock") -> ThreadingHTTPServer:
    """Build (but do not start) the MCP-over-HTTP server.

    ``port=0`` picks a free port — read it back from
    ``server.server_address[1]``. ``token=None`` means: use
    KEEPWORD_MCP_TOKEN / the token file when set, else no auth.
    """
    server = ThreadingHTTPServer((host, port), _MCPHttpHandler)
    server.daemon_threads = True
    server.mcp = MCPServer(store, provider_name)  # type: ignore[attr-defined]
    server.mcp_token = (token if token is not None
                        else load_token())  # type: ignore[attr-defined]
    server.mcp_sessions: set[str] = set()  # type: ignore[attr-defined]
    return server


def run_http(store, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
             token: str | None = None,
             provider_name: str = "mock") -> None:
    """Serve MCP over HTTP until interrupted. Blocking.

    Prints the URL and whether auth is on. The token itself is never
    printed — it lives in KEEPWORD_MCP_TOKEN or ~/.keepword/mcp_token.
    To expose publicly, point a free tunnel at the URL, e.g.
    ``npx localtunnel --port 8765`` or ``cloudflared tunnel --url
    http://localhost:8765``, and hand the tunnel URL to the MCP client.
    """
    server = create_http_server(store, host, port, token, provider_name)
    actual_port = server.server_address[1]
    auth = ("auth: bearer token on"
            if server.mcp_token else "auth: OFF (localhost only)")
    print(f"Keepword MCP over HTTP at http://{host}:{actual_port}/mcp "
          f"({auth})")
    print("Stop with Ctrl-C. For a public URL, tunnel it, e.g.: "
          f"npx localtunnel --port {actual_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
