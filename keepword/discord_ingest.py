"""Discord chat ingest (read-only, via the Discord REST API).

Needs KEEPWORD_DISCORD_TOKEN (a bot token from the user's own Discord
developer application — bring your own account) and
KEEPWORD_DISCORD_CHANNELS (comma-separated channel ids to read).
Uses plain urllib against https://discord.com/api/v10 — no discord.py
dependency. Read-only: only GET /channels/{id}/messages. Nothing is
sent, deleted, or modified.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Optional

from .models import SourceItem, SourceKind

DISCORD_API = "https://discord.com/api/v10"


class DiscordConnector:
    """Read-only Discord via the REST API (channels/{id}/messages).
    Bot token from KEEPWORD_DISCORD_TOKEN only; channel ids from
    KEEPWORD_DISCORD_CHANNELS (comma-separated)."""

    def __init__(self, token: Optional[str] = None,
                 channels: Optional[list[str]] = None, limit: int = 50,
                 urlopen=None):
        self.token = token or os.environ.get("KEEPWORD_DISCORD_TOKEN", "")
        self.channels = channels or [
            c.strip() for c in os.environ.get("KEEPWORD_DISCORD_CHANNELS", "").split(",")
            if c.strip()
        ]
        self.limit = limit
        # Injectable for tests (fake HTTP, no network).
        self._urlopen = urlopen or urllib.request.urlopen

    def configured(self) -> bool:
        return bool(self.token and self.channels)

    def _get(self, path: str) -> object:
        req = urllib.request.Request(
            DISCORD_API + path,
            headers={"Authorization": "Bot " + self.token,
                     "Accept": "application/json"})
        with self._urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def fetch(self) -> list[SourceItem]:
        if not self.configured():
            raise ValueError(
                "Discord not configured: set KEEPWORD_DISCORD_TOKEN (a bot "
                "token from your own Discord developer application) and "
                "KEEPWORD_DISCORD_CHANNELS (comma-separated channel ids)."
            )
        items: list[SourceItem] = []
        for channel in self.channels:
            data = self._get(f"/channels/{channel}/messages?limit={self.limit}")
            if isinstance(data, dict):  # Discord returns {"message": ...} on error
                raise ValueError(
                    f"Discord API error (channel {channel}): "
                    f"{data.get('message', data)}")
            for m in data:
                author = m.get("author", {}) if isinstance(m.get("author"), dict) else {}
                name = author.get("global_name") or author.get("username", "")
                items.append(SourceItem(
                    kind=SourceKind.SLACK,
                    source_id=f"discord:{channel}:{m.get('id', '')}",
                    sender=name,
                    subject="",
                    body=m.get("content", ""),
                    received_at=m.get("timestamp", ""),
                    thread=f"#{channel}",
                ))
        return items
