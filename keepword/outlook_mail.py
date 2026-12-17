"""Outlook / Microsoft 365 mail ingest (read-only).

Two free paths, both read-only, credentials from environment variables
only and never stored:

- ``OutlookMailConnector`` — IMAP to outlook.office365.com, the same
  pattern as GmailConnector in ingest.py. Needs KEEPWORD_OUTLOOK_USER
  and KEEPWORD_OUTLOOK_APP_PASSWORD (an app password, not the main
  password). Works with any Outlook.com / Microsoft 365 mailbox that
  has IMAP enabled.
- ``OutlookGraphMailConnector`` — Microsoft Graph ``/me/messages``
  (Mail.Read). Needs KEEPWORD_OUTLOOK_MAIL_TOKEN, an OAuth access
  token the user obtained with their own Microsoft account. This is a
  bring-your-own-account slot: the connector works at the original's
  level once the user plugs in their own token; without it the IMAP
  path above is the free default.

Nothing here sends, deletes, or modifies anything in the mailbox.
"""
from __future__ import annotations

import email
import email.policy
import html
import imaplib
import json
import os
import re
import urllib.request
from typing import Optional

from .models import SourceItem, SourceKind

OUTLOOK_IMAP_HOST = "outlook.office365.com"
GRAPH_MESSAGES_URL = "https://graph.microsoft.com/v1.0/me/messages"


def _email_body(msg) -> str:
    """Plain-text body of a parsed email message (same rule as
    ingest.py: first text/plain part, else the whole content)."""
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


def _strip_html(text: str) -> str:
    """Best-effort HTML -> plain text for Graph message bodies."""
    text = re.sub(r"(?i)<(br|p|div|li|tr|h[1-6])[^>]*>", "\n", text)
    text = re.sub(r"(?i)<[^>]+>", "", text)
    return html.unescape(text).strip()


# ---------------------------------------------------------------- IMAP
class OutlookMailConnector:
    """Read-only Outlook.com / Microsoft 365 mail over IMAP. Needs an
    app password: set KEEPWORD_OUTLOOK_USER and
    KEEPWORD_OUTLOOK_APP_PASSWORD. Fetches unread + recent inbox mail
    and returns SourceItems."""

    def __init__(self, user: Optional[str] = None, app_password: Optional[str] = None,
                 host: str = OUTLOOK_IMAP_HOST, limit: int = 50,
                 imap_class=None):
        self.user = user or os.environ.get("KEEPWORD_OUTLOOK_USER", "")
        self.app_password = app_password or os.environ.get(
            "KEEPWORD_OUTLOOK_APP_PASSWORD", "")
        self.host = host
        self.limit = limit
        # Injectable for tests (fake IMAP server, no network).
        self._imap_class = imap_class or imaplib.IMAP4_SSL

    def configured(self) -> bool:
        return bool(self.user and self.app_password)

    def fetch(self) -> list[SourceItem]:
        if not self.configured():
            raise ValueError(
                "Outlook mail not configured: set KEEPWORD_OUTLOOK_USER and "
                "KEEPWORD_OUTLOOK_APP_PASSWORD (an app password, not your "
                "main password)."
            )
        items: list[SourceItem] = []
        mail = self._imap_class(self.host)
        try:
            mail.login(self.user, self.app_password)
            mail.select("INBOX", readonly=True)
            _, data = mail.search(None, "ALL")
            ids = data[0].split()[-self.limit:]
            for msg_id in ids:
                _, msg_data = mail.fetch(msg_id, "(RFC822)")
                raw = msg_data[0][1]
                msg = email.message_from_bytes(raw, policy=email.policy.default)
                items.append(SourceItem(
                    kind=SourceKind.EMAIL,
                    source_id=f"outlook-imap:{msg_id.decode()}",
                    sender=str(msg.get("From", "")),
                    subject=str(msg.get("Subject", "")),
                    body=_email_body(msg),
                    received_at=str(msg.get("Date", "")),
                    thread=str(msg.get("Message-ID", "")),
                ))
        finally:
            try:
                mail.logout()
            except Exception:
                pass
        return items


# ---------------------------------------------------------------- Graph
class OutlookGraphMailConnector:
    """Read-only Outlook mail via Microsoft Graph (/me/messages).
    Access token from KEEPWORD_OUTLOOK_MAIL_TOKEN only — the user's own
    Microsoft account token, never stored. Separate from the calendar
    token (KEEPWORD_OUTLOOK_CALENDAR_TOKEN) because Mail.Read is a
    different scope."""

    def __init__(self, token: Optional[str] = None, limit: int = 50,
                 urlopen=None):
        self.token = token or os.environ.get("KEEPWORD_OUTLOOK_MAIL_TOKEN", "")
        self.limit = limit
        # Injectable for tests (fake HTTP, no network).
        self._urlopen = urlopen or urllib.request.urlopen

    def configured(self) -> bool:
        return bool(self.token)

    def fetch(self) -> list[SourceItem]:
        if not self.configured():
            raise ValueError(
                "Outlook Graph mail not configured: set "
                "KEEPWORD_OUTLOOK_MAIL_TOKEN to a Microsoft Graph access "
                "token with Mail.Read scope (your own Microsoft account)."
            )
        query = ("?$top=" + str(self.limit)
                 + "&$orderby=receivedDateTime desc"
                 + "&$select=id,subject,from,receivedDateTime,body,"
                   "internetMessageId,conversationId")
        req = urllib.request.Request(
            GRAPH_MESSAGES_URL + query,
            headers={"Authorization": "Bearer " + self.token,
                     "Accept": "application/json"})
        with self._urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if "error" in data:
            raise ValueError(
                "Microsoft Graph error: "
                + str(data["error"].get("message", data["error"])))
        items: list[SourceItem] = []
        for m in data.get("value", []):
            sender = m.get("from", {})
            addr = sender.get("emailAddress", {}) if isinstance(sender, dict) else {}
            body = m.get("body", {}) if isinstance(m.get("body"), dict) else {}
            content = body.get("content", "") or ""
            if body.get("contentType", "") == "html":
                content = _strip_html(content)
            items.append(SourceItem(
                kind=SourceKind.EMAIL,
                source_id=f"outlook-graph:{m.get('id', '')}",
                sender=addr.get("name") or addr.get("address", ""),
                subject=m.get("subject", ""),
                body=content.strip(),
                received_at=m.get("receivedDateTime", ""),
                thread=m.get("internetMessageId",
                             m.get("conversationId", "")),
            ))
        return items
