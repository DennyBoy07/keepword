"""Self-hosted Slack app for Keepword — free, stdlib only.

Bond has a Slack app; Keepword is CLI-only. This module is the free
local answer: a stdlib HTTP receiver for Slack's Events API and slash
commands, plus an outgoing poster that reuses ``send.py``'s
``SlackPoster``. No paid Slack plan is needed — Events API and slash
commands are free on Slack's free tier.

Free by default: answering ``/keepword brief`` or ``/keepword ask``
works out of the box against the local store, with no key and no
account. Two optional bring-your-own-key slots, both in the user's
own local environment (never bought by us, never stored in the repo):
- ``KEEPWORD_SLACK_SIGNING_SECRET`` — Slack gives this to you when you
  create the app (free). Required to verify incoming requests; without
  it the receiver refuses every request.
- ``KEEPWORD_SLACK_TOKEN`` — your own bot/user token (free, from your
  own Slack app). Required only to *post* proactive messages via
  ``post_to_slack``; answering slash commands and events uses Slack's
  ``response_url`` / reply, which needs no token.

Setup (free, ~10 minutes, no Marketplace listing):
1. Create a Slack app at https://api.slack.com/apps (free) in your own
   workspace: enable "Event Subscriptions" and "Slash Commands".
2. Expose this receiver publicly with a free tunnel, e.g.
   ``lt --port 8766`` (localtunnel) or ``cloudflared tunnel --url
   http://localhost:8766`` (Cloudflare Tunnel, free). Slack must be
   able to reach it over HTTPS — the tunnel gives you that URL.
3. Point Slack at it: Request URL
   ``https://<your-tunnel-url>/slack/events`` and slash command
   ``/keepword`` → ``https://<your-tunnel-url>/slack/commands``.
4. Copy the Signing Secret into ``KEEPWORD_SLACK_SIGNING_SECRET``
   (and the Bot Token into ``KEEPWORD_SLACK_TOKEN`` if you want
   proactive posts), then run ``serve()``.
5. In Slack: ``/keepword brief``, ``/keepword ask <question>``,
   ``/keepword prep <person>``, ``/keepword help``.

Honest scope note: this is a working self-hosted Slack app for the
user's own workspace. Full Slack app *distribution* — a Slack
Marketplace listing other workspaces can install — is out of scope
(it needs Slack's review process, not a paid plan, but it is a
distribution step, not code).

Safety — the approval gate is preserved: the Slack app only *reads*
the store and answers questions. It never sends email or Slack
messages on its own and never approves a draft. Draft approval stays
in the CLI / web dashboard, and any send still goes through
``ApprovalGate.send_approved``.

Public surface (the coordinator wires CLI commands later):
- ``verify_slack_signature(signing_secret, timestamp, body, signature,
  tolerance=300)`` — HMAC-SHA256 ``v0`` verification (Slack's scheme).
- ``handle_slash_command(text, store, today=None)`` — pure: returns
  the reply text for ``/keepword <text>``.
- ``handle_slack_event(payload, store, today=None)`` — pure: returns
  the reply dict for an Events API payload (url_verification,
  app_mention, message), or ``None`` when no reply is needed.
- ``post_to_slack(channel, text, transport=None)`` — outgoing post
  via ``SlackPoster`` (or a passed transport, e.g. the mock in tests).
- ``make_server(signing_secret, store_path, host, port)`` and
  ``serve(signing_secret, store_path, host="127.0.0.1", port=8766)``.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

from .brief import meeting_prep, morning_brief
from .send import SlackPoster, get_transport
from .store import Store

DEFAULT_PORT = 8766
SIGNATURE_VERSION = "v0"
MAX_TIMESTAMP_AGE = 300  # Slack rejects (and we reject) older requests

HELP_TEXT = (
    "Keepword — ask me about your work:\n"
    "• `/keepword brief` — your morning brief\n"
    "• `/keepword ask <question>` — search your to-dos\n"
    "• `/keepword prep <person>` — meeting prep for someone\n"
    "• `/keepword help` — this list\n"
    "I only read your list — I never send or approve anything."
)


# ------------------------------------------------------- signature check
def verify_slack_signature(signing_secret: str, timestamp: str,
                           body: bytes, signature: str,
                           tolerance: int = MAX_TIMESTAMP_AGE,
                           now: Optional[float] = None) -> bool:
    """Verify a Slack request signature (HMAC-SHA256, ``v0=`` scheme).

    ``body`` is the raw request bytes, exactly as received. Rejects
    stale timestamps (replay protection), missing/empty secrets, and
    malformed signatures. Uses ``hmac.compare_digest`` (constant time).
    Pure — no network."""
    if not signing_secret or not signature or not timestamp:
        return False
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    now = time.time() if now is None else now
    if abs(now - ts) > tolerance:
        return False
    if not signature.startswith(SIGNATURE_VERSION + "="):
        return False
    basestring = f"{SIGNATURE_VERSION}:{timestamp}:".encode("utf-8") + body
    expected = (SIGNATURE_VERSION + "="
                + hmac.new(signing_secret.encode("utf-8"), basestring,
                           hashlib.sha256).hexdigest())
    return hmac.compare_digest(expected, signature)


def sign_slack_request(signing_secret: str, timestamp: str,
                       body: bytes) -> str:
    """Build a valid ``v0=`` signature (for tests and local tooling)."""
    basestring = f"{SIGNATURE_VERSION}:{timestamp}:".encode("utf-8") + body
    return (SIGNATURE_VERSION + "="
            + hmac.new(signing_secret.encode("utf-8"), basestring,
                       hashlib.sha256).hexdigest())


# ------------------------------------------------------- answering (pure)
def answer_query(query: str, store: Store,
                 today: Optional[date] = None) -> str:
    """Answer a free-text question from the local store.

    Keyword search over to-dos (title / area / source / owner), with
    the top hits in priority order. No model call, no network."""
    today = today or date.today()
    hits = store.search_todos(query, today)
    if not hits:
        return (f"Nothing on your list matches “{query}”. "
                "Try `brief` for the full list.")
    lines = [f"Matches for “{query}”:"]
    for t in hits[:5]:
        due = f" (due {t.due})" if t.due else ""
        lines.append(f"• [{t.priority.value}] {t.title}{due} — {t.source_ref}")
    if len(hits) > 5:
        lines.append(f"…and {len(hits) - 5} more.")
    return "\n".join(lines)


def handle_slash_command(text: str, store: Store,
                         today: Optional[date] = None) -> str:
    """Reply text for ``/keepword <text>``. Pure — no network.

    Commands: ``brief`` (morning brief), ``ask <q>`` (search the list),
    ``prep <person>`` (meeting prep), ``help``. Anything else gets
    help. An empty command gets the brief — the most useful default."""
    today = today or date.today()
    text = (text or "").strip()
    if not text or text.lower() == "brief":
        return morning_brief(store, today)
    parts = text.split(None, 1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    if cmd == "ask":
        if not arg:
            return "Ask me about something — e.g. `/keepword ask report`."
        return answer_query(arg, store, today)
    if cmd == "prep":
        if not arg:
            return "Prep for whom? — e.g. `/keepword prep Ana`."
        return meeting_prep(store, arg, today)
    if cmd == "help":
        return HELP_TEXT
    return HELP_TEXT


def handle_slack_event(payload: dict, store: Store,
                       today: Optional[date] = None) -> Optional[dict]:
    """Reply dict for an Events API payload. Pure — no network.

    - ``url_verification`` → ``{"challenge": ...}`` (Slack's handshake).
    - ``app_mention`` → answer the mentioned text as a query.
    - ``message`` (DM to the bot, no subtype, not from a bot) → answer
      the message text as a query.
    - Everything else → ``None`` (no reply: retries, bot messages,
      message edits, unknown types are ignored so we never double-post
      or answer ourselves)."""
    today = today or date.today()
    event_type = payload.get("type")
    if event_type == "url_verification":
        challenge = payload.get("challenge")
        if challenge:
            return {"challenge": challenge}
        return None
    if event_type != "event_callback":
        return None
    event = payload.get("event") or {}
    kind = event.get("type")
    if kind == "app_mention":
        text = (event.get("text") or "").strip()
        # Strip the "<@U...>" mention prefix Slack puts at the start.
        if text.startswith("<@"):
            text = text.split(">", 1)[-1].strip()
        if not text:
            return {"text": morning_brief(store, today)}
        return {"text": answer_query(text, store, today)}
    if kind == "message":
        if event.get("subtype") or event.get("bot_id"):
            return None  # edits, bot messages, joins — never answer
        text = (event.get("text") or "").strip()
        if not text:
            return None
        return {"text": answer_query(text, store, today)}
    return None


# ------------------------------------------------------- outgoing posting
def post_to_slack(channel: str, text: str, transport=None) -> dict:
    """Post a message to Slack via ``SlackPoster`` (send.py's pattern).

    ``transport`` defaults to ``get_transport()`` — mock unless
    ``KEEPWORD_SEND_TRANSPORT=live`` and ``KEEPWORD_SLACK_TOKEN`` is
    set. Pass a ``MockTransport`` in tests: nothing leaves the machine.
    Callers (routines, nudges) are responsible for deciding *when* to
    post; this function only performs the post itself."""
    transport = transport or get_transport()
    return transport.post_slack(channel, text)


# ------------------------------------------------------- HTTP receiver
class _SlackHandler(BaseHTTPRequestHandler):
    """Receives Slack Events API + slash commands, verifies signatures.

    - POST /slack/events — JSON Events API payload; replies with the
      challenge or the answer JSON.
    - POST /slack/commands — form-encoded slash command; verifies the
      signature, runs ``handle_slash_command``, replies in-channel
      text. (Slash commands also carry a ``response_url`` Slack lets
      you POST a delayed reply to; this handler answers immediately,
      so no token is needed.)
    - Every request without a valid signature gets 401. Retries
      (``X-Slack-Retry-Num``) get a fast 200 with no action, so Slack
      never double-delivers an answer."""

    server_version = "KeepwordSlack/0.5.0"

    @property
    def _store(self) -> Store:
        return Store(self.server.store_path)  # type: ignore[attr-defined]

    @property
    def _signing_secret(self) -> str:
        return self.server.signing_secret  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # keep test output quiet
        pass

    def _send_json(self, body: dict, status: int = 200) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _verified(self, body: bytes) -> bool:
        return verify_slack_signature(
            self._signing_secret,
            self.headers.get("X-Slack-Request-Timestamp", ""),
            body,
            self.headers.get("X-Slack-Signature", ""))

    def do_POST(self):
        parsed = urlparse(self.path)
        body = self._read_body()
        if self.headers.get("X-Slack-Retry-Num"):
            # Slack retrying a delivery we already answered: ack fast.
            self._send_json({"ok": True})
            return
        if not self._verified(body):
            self._send_json({"ok": False, "error": "invalid signature"},
                            status=401)
            return
        if parsed.path == "/slack/events":
            try:
                payload = json.loads(body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_json({"ok": False, "error": "bad json"},
                                status=400)
                return
            reply = handle_slack_event(payload, self._store)
            self._send_json(reply if reply is not None else {"ok": True})
            return
        if parsed.path == "/slack/commands":
            fields = parse_qs(body.decode("utf-8", errors="replace"))
            text = fields.get("text", [""])[0]
            reply = handle_slash_command(text, self._store)
            self._send_json({"response_type": "in_channel", "text": reply})
            return
        self._send_json({"ok": False, "error": "not found"}, status=404)


def make_server(signing_secret: str, store_path: str | Path,
                host: str = "127.0.0.1",
                port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """Build the Slack receiver without starting it (for tests)."""
    server = ThreadingHTTPServer((host, port), _SlackHandler)
    server.signing_secret = signing_secret  # type: ignore[attr-defined]
    server.store_path = Path(store_path)  # type: ignore[attr-defined]
    server.daemon_threads = True
    return server


def serve(signing_secret: Optional[str] = None,
          store_path: str | Path = "~/.keepword/store.json",
          host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> None:
    """Serve the Slack receiver forever. Binds localhost only by
    default — put a free tunnel (localtunnel / cloudflared) in front
    of it so Slack can reach it; see the module docstring.

    The signing secret comes from ``KEEPWORD_SLACK_SIGNING_SECRET``
    when not passed. Without one the receiver refuses every request,
    so it will not start."""
    secret = signing_secret or os.environ.get("KEEPWORD_SLACK_SIGNING_SECRET", "")
    if not secret:
        raise ValueError(
            "Slack signing secret missing: set KEEPWORD_SLACK_SIGNING_SECRET "
            "(from your Slack app's Basic Information page) or pass it in.")
    server = make_server(secret, Path(store_path).expanduser(), host, port)
    print(f"Keepword Slack receiver at http://{host}:{server.server_address[1]}/ "
          f"— expose it with a tunnel (see keepword/slack_app.py docstring)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
