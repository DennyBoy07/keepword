"""Ingestion connectors: Gmail (IMAP, read-only), Slack (Web API),
Outlook mail (IMAP + Microsoft Graph), Teams / iMessage / Discord
chat, meeting-notes files (generic plus native Granola / Fireflies /
Fathom exports and APIs), and the built-in sample loader.

All connectors are READ-ONLY. Credentials come from environment variables
only and are never stored. Nothing here sends, deletes, or modifies
anything in the source system.
"""
from __future__ import annotations

import email
import email.policy
import imaplib
import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Iterable, Optional

from .models import SourceItem, SourceKind
from .notes_parsers import (
    FathomApiConnector,
    FirefliesApiConnector,
    GranolaApiConnector,
    detect_notes_format,
    parse_notes_export,
)
from .outlook_mail import OutlookGraphMailConnector, OutlookMailConnector
from .teams import TeamsConnector
from .imessage import IMessageConnector
from .discord_ingest import DiscordConnector


# ---------------------------------------------------------------- Gmail
class GmailConnector:
    """Read-only Gmail over IMAP. Needs an app password, never the main
    password: set KEEPWORD_GMAIL_USER and KEEPWORD_GMAIL_APP_PASSWORD.
    Fetches unread + recent inbox mail and returns SourceItems."""

    def __init__(self, user: Optional[str] = None, app_password: Optional[str] = None,
                 host: str = "imap.gmail.com", limit: int = 50):
        self.user = user or os.environ.get("KEEPWORD_GMAIL_USER", "")
        self.app_password = app_password or os.environ.get("KEEPWORD_GMAIL_APP_PASSWORD", "")
        self.host = host
        self.limit = limit

    def configured(self) -> bool:
        return bool(self.user and self.app_password)

    def fetch(self) -> list[SourceItem]:
        if not self.configured():
            raise ValueError(
                "Gmail not configured: set KEEPWORD_GMAIL_USER and "
                "KEEPWORD_GMAIL_APP_PASSWORD (an app password, not your "
                "main password)."
            )
        items: list[SourceItem] = []
        mail = imaplib.IMAP4_SSL(self.host)
        try:
            mail.login(self.user, self.app_password)
            mail.select("INBOX", readonly=True)
            _, data = mail.search(None, "ALL")
            ids = data[0].split()[-self.limit:]
            for msg_id in ids:
                _, msg_data = mail.fetch(msg_id, "(RFC822)")
                raw = msg_data[0][1]
                msg = email.message_from_bytes(raw, policy=email.policy.default)
                body = _email_body(msg)
                items.append(SourceItem(
                    kind=SourceKind.EMAIL,
                    source_id=f"gmail:{msg_id.decode()}",
                    sender=str(msg.get("From", "")),
                    subject=str(msg.get("Subject", "")),
                    body=body,
                    received_at=str(msg.get("Date", "")),
                    thread=str(msg.get("Message-ID", "")),
                ))
        finally:
            try:
                mail.logout()
            except Exception:
                pass
        return items


def _email_body(msg) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                try:
                    return part.get_content()
                except Exception:
                    continue
        return ""
    try:
        return msg.get_content()
    except Exception:
        return ""


# ---------------------------------------------------------------- Slack
class SlackConnector:
    """Read-only Slack via the Web API (conversations.history). Token from
    KEEPWORD_SLACK_TOKEN only (a user or bot token with history scope).
    Channel list from KEEPWORD_SLACK_CHANNELS (comma-separated ids)."""

    API = "https://slack.com/api"

    def __init__(self, token: Optional[str] = None, channels: Optional[list[str]] = None,
                 limit: int = 50):
        self.token = token or os.environ.get("KEEPWORD_SLACK_TOKEN", "")
        self.channels = channels or [
            c.strip() for c in os.environ.get("KEEPWORD_SLACK_CHANNELS", "").split(",") if c.strip()
        ]
        self.limit = limit

    def configured(self) -> bool:
        return bool(self.token and self.channels)

    def _api(self, method: str, params: dict) -> dict:
        url = f"{self.API}/{method}?" + "&".join(
            f"{k}={urllib.request.quote(str(v))}" for k, v in params.items())
        req = urllib.request.Request(url, headers={
            "Authorization": "Bearer " + self.token})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
        if not data.get("ok"):
            raise ValueError(f"Slack API error ({method}): {data.get('error')}")
        return data

    def fetch(self) -> list[SourceItem]:
        if not self.configured():
            raise ValueError(
                "Slack not configured: set KEEPWORD_SLACK_TOKEN and "
                "KEEPWORD_SLACK_CHANNELS (comma-separated channel ids)."
            )
        items: list[SourceItem] = []
        users: dict[str, str] = {}
        for channel in self.channels:
            data = self._api("conversations.history",
                             {"channel": channel, "limit": self.limit})
            for m in data.get("messages", []):
                user = m.get("user", "")
                if user and user not in users:
                    try:
                        u = self._api("users.info", {"user": user})
                        users[user] = u.get("user", {}).get("real_name", user)
                    except Exception:
                        users[user] = user
                items.append(SourceItem(
                    kind=SourceKind.SLACK,
                    source_id=f"slack:{channel}:{m.get('ts', '')}",
                    sender=users.get(user, user),
                    subject="",
                    body=m.get("text", ""),
                    received_at=m.get("ts", ""),
                    thread=f"#{channel}",
                ))
        return items


# ------------------------------------------------------- meeting notes
def import_notes_file(path: str | Path) -> list[SourceItem]:
    """Import meeting notes from a Markdown (.md/.txt) or JSON file.

    Markdown: each top-level section (## Heading) becomes one item; the
    heading is the meeting name, the section body is the text. JSON: a
    list of {sender, subject, body, date, meeting} objects, or a single
    such object.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Notes file not found: {path}")
    # Native Granola / Fireflies / Fathom exports first; anything else
    # falls through to the generic Markdown/JSON importer below.
    if detect_notes_format(path) is not None:
        return parse_notes_export(path)
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = [data]
        items = []
        for i, d in enumerate(data):
            items.append(SourceItem(
                kind=SourceKind.NOTES,
                source_id=f"notes:{path.name}:{i}",
                sender=d.get("sender", d.get("speaker", "")),
                subject=d.get("subject", d.get("title", "")),
                body=d.get("body", d.get("text", "")),
                received_at=d.get("date", d.get("received_at", "")),
                thread=d.get("meeting", d.get("thread", path.stem)),
            ))
        return items
    text = path.read_text(encoding="utf-8")
    sections = re.split(r"(?m)^##\s+", text)
    items: list[SourceItem] = []
    for i, section in enumerate(sections):
        section = section.strip()
        if not section:
            continue
        lines = section.splitlines()
        heading = lines[0].strip() if lines else path.stem
        body = "\n".join(lines[1:]).strip()
        # Attribute lines like "Ana: I'll send it Friday" to speakers.
        items.append(SourceItem(
            kind=SourceKind.NOTES,
            source_id=f"notes:{path.name}:{i}",
            sender="",
            subject=heading,
            body=body,
            received_at="",
            thread=heading,
        ))
    if not items:  # no ## headings: whole file is one note
        items.append(SourceItem(
            kind=SourceKind.NOTES, source_id=f"notes:{path.name}:0",
            sender="", subject=path.stem, body=text.strip(),
            received_at="", thread=path.stem,
        ))
    return items


def import_notes_dir(directory: str | Path) -> list[SourceItem]:
    items: list[SourceItem] = []
    for path in sorted(Path(directory).glob("*")):
        if path.suffix.lower() in (".md", ".txt", ".json") and path.is_file():
            items.extend(import_notes_file(path))
    return items


# ------------------------------------------------------------- samples
def load_samples() -> list[SourceItem]:
    """Built-in sample email / Slack / notes for the offline demo and tests."""
    from .sample_data import SAMPLE_ITEMS
    return [SourceItem.from_dict(d) for d in SAMPLE_ITEMS]


def ingest_all(use_samples: bool = False, notes_dir: Optional[str] = None,
                gmail: bool = False, slack: bool = False,
                outlook: bool = False, outlook_graph: bool = False,
                teams: bool = False, imessage: bool = False,
                discord: bool = False, granola: bool = False,
                fireflies: bool = False, fathom: bool = False) -> list[SourceItem]:
    """Pull from every configured source. With nothing configured and no
    samples requested, returns an empty list (and never fails). Each
    ``*_`` flag pulls from that connector; a flagged connector raises
    ValueError when its credentials are missing, like gmail/slack."""
    items: list[SourceItem] = []
    if use_samples:
        items.extend(load_samples())
    if notes_dir:
        items.extend(import_notes_dir(notes_dir))
    if gmail:
        items.extend(GmailConnector().fetch())
    if slack:
        items.extend(SlackConnector().fetch())
    if outlook:
        items.extend(OutlookMailConnector().fetch())
    if outlook_graph:
        items.extend(OutlookGraphMailConnector().fetch())
    if teams:
        items.extend(TeamsConnector().fetch())
    if imessage:
        items.extend(IMessageConnector().fetch())
    if discord:
        items.extend(DiscordConnector().fetch())
    if granola:
        items.extend(GranolaApiConnector().fetch())
    if fireflies:
        items.extend(FirefliesApiConnector().fetch())
    if fathom:
        items.extend(FathomApiConnector().fetch())
    return items
