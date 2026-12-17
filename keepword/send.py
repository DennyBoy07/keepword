"""Live senders: Gmail (SMTP) and Slack (Web API), plus a mock transport.

Sending is NEVER automatic. A transport only runs when the approval gate
hands it an approved draft (see approval.py `send_approved`): pending or
denied drafts are refused, and every send — and every refused attempt —
is written to the store's audit log.

Transports:
- ``MockTransport`` (default): records what *would* have been sent, in
  memory only. This is what the offline demo, the tests, and CI use — no
  account, no network, no credentials.
- ``GmailSender``: real sending over SMTP (smtp.gmail.com:587, STARTTLS)
  with the same app password the read-only Gmail connector uses.
  Credentials come from environment variables only, never hardcoded.
- ``SlackPoster``: real posting via Slack's ``chat.postMessage`` Web API
  with the token from the environment.

Choose with ``get_transport("mock" | "live")`` or the
``KEEPWORD_SEND_TRANSPORT`` env var (default: ``mock``).
"""
from __future__ import annotations

import json
import os
import smtplib
import urllib.request
from email.message import EmailMessage
from typing import Optional

GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 587
SLACK_API = "https://slack.com/api"


class Transport:
    """Interface every sender implements."""

    name = "base"

    def send_email(self, to: str, subject: str, body: str) -> dict:
        raise NotImplementedError

    def post_slack(self, channel: str, text: str) -> dict:
        raise NotImplementedError


class MockTransport(Transport):
    """Records what would have been sent. No network, no credentials.

    ``sent`` is a list of dicts, each with ``via`` ("email"/"slack"),
    the destination, and the content — so tests and the demo can prove
    the approval gate + send flow without any account."""

    name = "mock"

    def __init__(self):
        self.sent: list[dict] = []

    def send_email(self, to: str, subject: str, body: str) -> dict:
        record = {"via": "email", "to": to, "subject": subject, "body": body}
        self.sent.append(record)
        return {"ok": True, "transport": "mock", "via": "email", "to": to,
                "detail": "recorded (mock transport — nothing actually sent)"}

    def post_slack(self, channel: str, text: str) -> dict:
        record = {"via": "slack", "channel": channel, "text": text}
        self.sent.append(record)
        return {"ok": True, "transport": "mock", "via": "slack",
                "channel": channel,
                "detail": "recorded (mock transport — nothing actually sent)"}


class GmailSender(Transport):
    """Real Gmail sending over SMTP. User + app password from env only."""

    name = "gmail"

    def __init__(self, user: Optional[str] = None,
                 app_password: Optional[str] = None,
                 host: str = GMAIL_SMTP_HOST, port: int = GMAIL_SMTP_PORT):
        self.user = user or os.environ.get("KEEPWORD_GMAIL_USER", "")
        self.app_password = (
            app_password or os.environ.get("KEEPWORD_GMAIL_APP_PASSWORD", ""))
        self.host = host
        self.port = port

    def configured(self) -> bool:
        return bool(self.user and self.app_password)

    def _require_config(self) -> None:
        if not self.configured():
            raise ValueError(
                "Gmail sending not configured: set KEEPWORD_GMAIL_USER and "
                "KEEPWORD_GMAIL_APP_PASSWORD (an app password, not your main "
                "password)."
            )

    def send_email(self, to: str, subject: str, body: str) -> dict:
        if "@" not in to:
            raise ValueError(f"Not an email address, cannot send: {to!r}")
        self._require_config()
        msg = EmailMessage()
        msg["From"] = self.user
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP(self.host, self.port, timeout=30) as smtp:
            smtp.ehlo()
            smtp.starttls()
            smtp.ehlo()
            smtp.login(self.user, self.app_password)
            smtp.send_message(msg)
        return {"ok": True, "transport": "gmail", "via": "email", "to": to,
                "detail": f"sent via {self.host}"}

    def post_slack(self, channel: str, text: str) -> dict:
        raise ValueError(
            "GmailSender cannot post to Slack — use SlackPoster or the "
            "'live' transport, which routes each channel to its sender.")


class SlackPoster(Transport):
    """Real Slack posting via chat.postMessage. Token from env only."""

    name = "slack"

    def __init__(self, token: Optional[str] = None):
        self.token = token or os.environ.get("KEEPWORD_SLACK_TOKEN", "")

    def configured(self) -> bool:
        return bool(self.token)

    def _require_config(self) -> None:
        if not self.configured():
            raise ValueError(
                "Slack sending not configured: set KEEPWORD_SLACK_TOKEN "
                "(a user or bot token with chat:write scope)."
            )

    def send_email(self, to: str, subject: str, body: str) -> dict:
        raise ValueError(
            "SlackPoster cannot send email — use GmailSender or the 'live' "
            "transport, which routes each channel to its sender.")

    def post_slack(self, channel: str, text: str) -> dict:
        if not channel:
            raise ValueError("Slack needs a channel id or name to post to.")
        self._require_config()
        payload = json.dumps({"channel": channel, "text": text}).encode("utf-8")
        req = urllib.request.Request(
            f"{SLACK_API}/chat.postMessage", data=payload,
            headers={"Authorization": "Bearer " + self.token,
                     "Content-Type": "application/json; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not data.get("ok"):
            raise ValueError(f"Slack API error (chat.postMessage): {data.get('error')}")
        return {"ok": True, "transport": "slack", "via": "slack",
                "channel": channel,
                "detail": f"posted (ts {data.get('ts', '')})"}


class LiveTransport(Transport):
    """Routes each channel to its real sender: email → Gmail, slack → Slack.

    Built from the two real senders so the approval gate has one object
    to call. Still refuses to do anything unless configured — a missing
    credential raises a clear error instead of silently doing nothing."""

    name = "live"

    def __init__(self, gmail: Optional[GmailSender] = None,
                 slack: Optional[SlackPoster] = None):
        self.gmail = gmail or GmailSender()
        self.slack = slack or SlackPoster()

    def configured(self) -> bool:
        return self.gmail.configured() or self.slack.configured()

    def send_email(self, to: str, subject: str, body: str) -> dict:
        return self.gmail.send_email(to, subject, body)

    def post_slack(self, channel: str, text: str) -> dict:
        return self.slack.post_slack(channel, text)


def get_transport(name: Optional[str] = None) -> Transport:
    """'mock' (default, offline, records only) or 'live' (real senders).

    The name can also come from the KEEPWORD_SEND_TRANSPORT env var.
    Live never sends on its own — it only runs when the approval gate
    hands it an approved draft."""
    name = (name or os.environ.get("KEEPWORD_SEND_TRANSPORT", "mock")).lower()
    if name == "mock":
        return MockTransport()
    if name == "live":
        return LiveTransport()
    raise ValueError(f"Unknown transport {name!r}: use 'mock' or 'live'.")
