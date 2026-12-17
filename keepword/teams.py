"""Microsoft Teams chat ingest (read-only, via Microsoft Graph).

Honest note: Bond itself lists Teams chat as "coming soon" in its own
integrations summary, so this is a bonus beyond the original — it works
at the original's level anyway, because the original does not have it
yet.

Needs KEEPWORD_TEAMS_TOKEN: a Microsoft Graph OAuth access token with
Chat.Read scope, from the user's own Microsoft account (bring your own
account — Keepword never buys or stores keys). Read-only: lists the
user's chats, then reads recent messages from each. Nothing is sent,
deleted, or modified.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Optional

from .models import SourceItem, SourceKind

GRAPH_BASE = "https://graph.microsoft.com/v1.0"


class TeamsConnector:
    """Read-only Microsoft Teams chat via Graph (/me/chats, then
    /chats/{id}/messages). Token from KEEPWORD_TEAMS_TOKEN only."""

    def __init__(self, token: Optional[str] = None, limit: int = 50,
                 chats_limit: int = 20, urlopen=None):
        self.token = token or os.environ.get("KEEPWORD_TEAMS_TOKEN", "")
        self.limit = limit
        self.chats_limit = chats_limit
        # Injectable for tests (fake HTTP, no network).
        self._urlopen = urlopen or urllib.request.urlopen

    def configured(self) -> bool:
        return bool(self.token)

    def _get(self, path: str) -> dict:
        req = urllib.request.Request(
            GRAPH_BASE + path,
            headers={"Authorization": "Bearer " + self.token,
                     "Accept": "application/json"})
        with self._urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if "error" in data:
            raise ValueError(
                "Microsoft Graph error: "
                + str(data["error"].get("message", data["error"])))
        return data

    def fetch(self) -> list[SourceItem]:
        if not self.configured():
            raise ValueError(
                "Teams not configured: set KEEPWORD_TEAMS_TOKEN to a "
                "Microsoft Graph access token with Chat.Read scope (your "
                "own Microsoft account)."
            )
        items: list[SourceItem] = []
        chats = self._get(f"/me/chats?$top={self.chats_limit}").get("value", [])
        for chat in chats:
            chat_id = chat.get("id", "")
            topic = chat.get("topic") or "Teams chat"
            members = ", ".join(
                m.get("displayName", "")
                for m in chat.get("members", [])
                if isinstance(m, dict) and m.get("displayName"))
            data = self._get(
                f"/chats/{urllib.request.quote(chat_id, safe='')}"
                f"/messages?$top={self.limit}")
            for m in data.get("value", []):
                if m.get("messageType") != "message":
                    continue
                sender = m.get("from", {})
                user = sender.get("user", {}) if isinstance(sender, dict) else {}
                body = m.get("body", {}) if isinstance(m.get("body"), dict) else {}
                content = (body.get("content", "") or "").strip()
                if not content:
                    continue
                items.append(SourceItem(
                    kind=SourceKind.SLACK,
                    source_id=f"teams:{chat_id}:{m.get('id', '')}",
                    sender=user.get("displayName", ""),
                    subject="",
                    body=content,
                    received_at=m.get("createdDateTime", ""),
                    thread=members or topic,
                ))
        return items
