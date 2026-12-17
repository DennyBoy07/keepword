"""iMessage ingest (read-only, macOS only).

Reads the local macOS Messages database (~/Library/Messages/chat.db)
through a read-only sqlite connection — the database stays untouched,
no message is sent, deleted, or marked read. Free and local: no
account, no key, no network.

macOS only by design: the database exists only on a Mac. On any other
platform the connector refuses cleanly (``configured()`` is False and
``fetch()`` explains why) instead of failing obscurely. The database
path is injectable so tests can point at a fixture database.
"""
from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote as _url_quote

from .models import SourceItem, SourceKind

DEFAULT_DB_PATH = Path.home() / "Library" / "Messages" / "chat.db"
# Apple epoch: Messages stores dates as seconds since 2001-01-01 UTC.
# Newer macOS versions store nanoseconds in the same column.
APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)

_MESSAGES_SQL = """
SELECT m.ROWID, m.text, m.date, m.is_from_me, h.id AS handle,
       c.display_name AS chat_name
FROM message m
LEFT JOIN handle h ON m.handle_id = h.ROWID
LEFT JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
LEFT JOIN chat c ON cmj.chat_id = c.ROWID
WHERE m.text IS NOT NULL AND m.text != ''
  AND m.item_type = 0
ORDER BY m.date DESC
LIMIT ?
"""


def _apple_date_to_iso(raw: int) -> str:
    """Convert an Apple-epoch timestamp (seconds, or nanoseconds on
    newer macOS) to an ISO string. Returns "" when unparseable."""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return ""
    if value > 10**15:  # nanoseconds
        value = value // 10**9
    try:
        return (APPLE_EPOCH + timedelta(seconds=value)).isoformat()
    except (OverflowError, ValueError):
        return ""


class IMessageConnector:
    """Read-only iMessage from the local macOS Messages database."""

    def __init__(self, db_path: Optional[str | Path] = None, limit: int = 50,
                 platform: Optional[str] = None):
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.limit = limit
        # Injectable for tests (lets a Linux test run the macOS path
        # against a fixture database); defaults to the real platform.
        self._platform = platform or sys.platform

    def configured(self) -> bool:
        """True only on macOS with a readable Messages database."""
        return self._platform == "darwin" and self.db_path.exists()

    def fetch(self) -> list[SourceItem]:
        if self._platform != "darwin":
            raise ValueError(
                "iMessage is macOS only: the Messages database "
                "(~/Library/Messages/chat.db) exists only on a Mac. "
                f"This machine reports platform {self._platform!r}."
            )
        if not self.db_path.exists():
            raise ValueError(
                "iMessage database not found: "
                f"{self.db_path} — is Messages set up on this Mac?"
            )
        items: list[SourceItem] = []
        # mode=ro: open read-only; uri=True is required for the query.
        uri = f"file:{_url_quote(str(self.db_path))}?mode=ro"
        con = sqlite3.connect(uri, uri=True)
        try:
            rows = con.execute(_MESSAGES_SQL, (self.limit,)).fetchall()
        finally:
            con.close()
        for rowid, text, date_raw, is_from_me, handle, chat_name in rows:
            sender = "me" if is_from_me else (handle or "")
            items.append(SourceItem(
                kind=SourceKind.SLACK,
                source_id=f"imessage:{rowid}",
                sender=sender,
                subject="",
                body=text or "",
                received_at=_apple_date_to_iso(date_raw),
                thread=chat_name or handle or "iMessage",
            ))
        return items
