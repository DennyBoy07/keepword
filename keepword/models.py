"""Core data models for Keepword.

Clean-room code, written for this project. No Bond code, text, or assets.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
from typing import Optional

__version__ = "0.5.0"


class Priority(str, Enum):
    P0 = "P0"  # Critical
    P1 = "P1"  # High
    P2 = "P2"  # Medium
    P3 = "P3"  # Low

    @property
    def label(self) -> str:
        return {"P0": "Critical", "P1": "High", "P2": "Medium", "P3": "Low"}[self.value]


class TodoStatus(str, Enum):
    ACTIVE = "active"
    MONITORING = "monitoring"  # delegated / awaiting someone else
    SNOOZED = "snoozed"
    DONE = "done"


class SourceKind(str, Enum):
    EMAIL = "email"
    SLACK = "slack"
    NOTES = "notes"
    CALENDAR = "calendar"
    MANUAL = "manual"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def fingerprint(*parts: str) -> str:
    """Stable dedupe key for a source item / extracted to-do."""
    joined = "\n".join(p.strip().lower() for p in parts if p)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


@dataclass
class SourceItem:
    """One normalized message/note pulled from a source."""

    kind: SourceKind
    source_id: str  # id inside the source system (message id, file path...)
    sender: str = ""
    subject: str = ""
    body: str = ""
    received_at: str = ""  # ISO date/time, may be date-only
    thread: str = ""  # thread / channel / meeting name

    def text(self) -> str:
        return f"{self.subject}\n{self.body}".strip()

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "SourceItem":
        return cls(
            kind=SourceKind(d.get("kind", "manual")),
            source_id=d.get("source_id", ""),
            sender=d.get("sender", ""),
            subject=d.get("subject", ""),
            body=d.get("body", ""),
            received_at=d.get("received_at", ""),
            thread=d.get("thread", ""),
        )


@dataclass
class Todo:
    """One item on the prioritized to-do list."""

    id: str
    title: str
    priority: Priority = Priority.P2
    status: TodoStatus = TodoStatus.ACTIVE
    due: str = ""  # ISO date, "" = no due date
    due_label: str = "Later"  # Now / Today / This week / Later
    owner: str = ""  # who has to do it; "" = the user
    owed_by: str = ""  # when someone else owes it to the user
    owed_to: str = ""  # who the user owes it to
    area: str = ""  # e.g. Sales, Ops, Strategy
    source_kind: SourceKind = SourceKind.MANUAL
    source_id: str = ""
    source_ref: str = ""  # human-readable link back, e.g. "Slack #general — Ana"
    reason: str = ""  # why this priority / why it surfaced
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    done_at: str = ""
    done_reason: str = ""
    snoozed_until: str = ""
    score: float = 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["priority"] = self.priority.value
        d["status"] = self.status.value
        d["source_kind"] = self.source_kind.value
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Todo":
        return cls(
            id=d["id"],
            title=d["title"],
            priority=Priority(d.get("priority", "P2")),
            status=TodoStatus(d.get("status", "active")),
            due=d.get("due", ""),
            due_label=d.get("due_label", "Later"),
            owner=d.get("owner", ""),
            owed_by=d.get("owed_by", ""),
            owed_to=d.get("owed_to", ""),
            area=d.get("area", ""),
            source_kind=SourceKind(d.get("source_kind", "manual")),
            source_id=d.get("source_id", ""),
            source_ref=d.get("source_ref", ""),
            reason=d.get("reason", ""),
            created_at=d.get("created_at", ""),
            updated_at=d.get("updated_at", ""),
            done_at=d.get("done_at", ""),
            done_reason=d.get("done_reason", ""),
            snoozed_until=d.get("snoozed_until", ""),
            score=float(d.get("score", 0.0)),
        )

    def is_overdue(self, today: Optional[date] = None) -> bool:
        if not self.due:
            return False
        today = today or date.today()
        try:
            return date.fromisoformat(self.due) < today and self.status == TodoStatus.ACTIVE
        except ValueError:
            return False


@dataclass
class Promise:
    """A tracked commitment: someone said they would do something by when."""

    id: str
    text: str
    promisor: str  # who promised ("" = the user)
    promisee: str = ""  # who it was promised to
    due: str = ""  # ISO date
    todo_id: str = ""  # linked to-do, if one was created
    source_ref: str = ""
    fulfilled: bool = False
    created_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Promise":
        return cls(
            id=d["id"],
            text=d["text"],
            promisor=d.get("promisor", ""),
            promisee=d.get("promisee", ""),
            due=d.get("due", ""),
            todo_id=d.get("todo_id", ""),
            source_ref=d.get("source_ref", ""),
            fulfilled=bool(d.get("fulfilled", False)),
            created_at=d.get("created_at", ""),
        )


@dataclass
class CalendarEvent:
    """One calendar event (meeting). Read-only sync: events are stored
    so meeting prep and the morning brief can use them; Keepword never
    creates, moves, or deletes events."""

    id: str
    title: str
    start: str = ""  # ISO date or datetime, e.g. "2026-12-17" / "2026-12-17T10:00:00"
    end: str = ""
    description: str = ""
    location: str = ""
    attendees: list[str] = field(default_factory=list)
    source: str = ""  # "google" / "outlook" / "ics" / "mock"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "CalendarEvent":
        return cls(
            id=d["id"],
            title=d.get("title", ""),
            start=d.get("start", ""),
            end=d.get("end", ""),
            description=d.get("description", ""),
            location=d.get("location", ""),
            attendees=list(d.get("attendees", [])),
            source=d.get("source", ""),
        )


@dataclass
class DraftAction:
    """Something Keepword drafted that needs a human's approval before it
    happens. Nothing is sent, done, or deleted while a draft is pending."""

    id: str
    kind: str  # e.g. "follow_up_email", "delegate", "check_off", "delete"
    title: str
    body: str
    target: str = ""  # who / where it would go
    todo_id: str = ""
    status: str = "pending"  # pending / approved / denied / sent
    via: str = ""  # send channel: "email" or "slack" ("" = not set yet)
    address: str = ""  # where to send: email address or Slack channel id
    created_at: str = field(default_factory=_now_iso)
    decided_at: str = ""
    decided_by: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "DraftAction":
        return cls(
            id=d["id"],
            kind=d.get("kind", ""),
            title=d.get("title", ""),
            body=d.get("body", ""),
            target=d.get("target", ""),
            todo_id=d.get("todo_id", ""),
            status=d.get("status", "pending"),
            via=d.get("via", ""),
            address=d.get("address", ""),
            created_at=d.get("created_at", ""),
            decided_at=d.get("decided_at", ""),
            decided_by=d.get("decided_by", ""),
        )


def to_jsonable(obj) -> str:
    return json.dumps(obj, indent=2, sort_keys=True)
