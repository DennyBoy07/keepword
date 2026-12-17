"""Calendar sync (read-only): Google Calendar + Outlook events.

Bond reads Google Calendar and Outlook. Keepword does the same, read-only:
events flow into meeting prep (who you're meeting, what you promised
them) and the morning brief (today's meetings), and commitments written
in an event's description are extracted as to-dos like any other source.
Keepword never creates, moves, or deletes events.

Sources (all read-only, credentials from env only, never stored):
- ``ics``: plain .ics feed URLs — the same URL Google Calendar's "Secret
  address in iCal format" and Outlook's "Publish calendar" give you.
  Set KEEPWORD_CALENDAR_ICS_URLS (comma-separated). No account sign-in
  needed beyond the feed URL itself.
- ``google``: Google Calendar API v3 (read-only events.list) with an
  OAuth access token from KEEPWORD_GOOGLE_CALENDAR_TOKEN.
- ``outlook``: Microsoft Graph calendarView (read-only) with an access
  token from KEEPWORD_OUTLOOK_CALENDAR_TOKEN.
- ``mock``: built-in sample events. Used by the demo, the tests, and CI —
  no account, no network.

``fetch_calendar_all()`` tries every configured source and reports which
were skipped, so `run --calendar` never fails just because one source
isn't set up.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from datetime import date, datetime, timedelta
from typing import Optional

from .models import CalendarEvent, SourceItem, SourceKind

GOOGLE_EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
OUTLOOK_EVENTS_URL = "https://graph.microsoft.com/v1.0/me/calendarview"


# ------------------------------------------------------------------ parsing
def _ics_datetime(value: str) -> str:
    """ICS date/time value -> ISO date or datetime.

    "20261216T093000Z" -> "2026-12-16T09:30:00"; "20261216" -> "2026-12-16".
    Timezone info is dropped (display/comparison use local wall time)."""
    value = value.strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})", value)
    if m:
        y, mo, d, h, mi, s = m.groups()
        return f"{y}-{mo}-{d}T{h}:{mi}:{s}"
    m = re.match(r"^(\d{4})(\d{2})(\d{2})$", value)
    if m:
        y, mo, d = m.groups()
        return f"{y}-{mo}-{d}"
    return value


def _ics_unescape(value: str) -> str:
    return (value.replace("\\n", "\n").replace("\\N", "\n")
            .replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\"))


def _attendee_name(value: str, params: str = "") -> str:
    """ATTENDEE value -> display name. Prefers CN= (which lives in the
    property parameters), else the address."""
    m = re.search(r"CN=([^;:]+)", params)
    if m:
        return m.group(1).strip()
    value = value.strip()
    addr = value.split(":", 1)[-1].strip()
    if addr.lower().startswith("mailto:"):
        addr = addr[7:]
    if "@" in addr:
        return addr.split("@")[0].replace(".", " ").title()
    return addr


def parse_ics(text: str, source: str = "ics") -> list[CalendarEvent]:
    """Parse an .ics feed (RFC 5545) into CalendarEvents. Stdlib only.

    Handles folded lines, date and date-time starts, descriptions,
    locations, and attendees. Malformed events are skipped, not fatal."""
    # Unfold: a line starting with a space/tab continues the previous line.
    unfolded: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line[:1] in (" ", "\t") and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    events: list[CalendarEvent] = []
    current: dict | None = None
    for line in unfolded:
        if line == "BEGIN:VEVENT":
            current = {"attendees": []}
            continue
        if line == "END:VEVENT":
            if current and current.get("title"):
                events.append(CalendarEvent(
                    id=current.get("uid") or f"ics:{len(events)}",
                    title=current["title"],
                    start=current.get("start", ""),
                    end=current.get("end", ""),
                    description=current.get("description", ""),
                    location=current.get("location", ""),
                    attendees=current.get("attendees", []),
                    source=source,
                ))
            current = None
            continue
        if current is None or ":" not in line:
            continue
        raw_name, _, value = line.partition(":")
        params = raw_name.split(";", 1)[1] if ";" in raw_name else ""
        name = raw_name.split(";", 1)[0].upper()
        if name == "UID":
            current["uid"] = value.strip()
        elif name == "SUMMARY":
            current["title"] = _ics_unescape(value.strip())
        elif name == "DESCRIPTION":
            current["description"] = _ics_unescape(value.strip())
        elif name == "LOCATION":
            current["location"] = _ics_unescape(value.strip())
        elif name == "DTSTART":
            current["start"] = _ics_datetime(value)
        elif name == "DTEND":
            current["end"] = _ics_datetime(value)
        elif name == "ATTENDEE":
            who = _attendee_name(value, params)
            if who:
                current["attendees"].append(who)
    return events


def event_date(event: CalendarEvent) -> Optional[date]:
    """The calendar date an event starts on, or None if unparseable."""
    if not event.start:
        return None
    try:
        return datetime.fromisoformat(
            event.start.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def event_time_label(event: CalendarEvent) -> str:
    """"09:30" for a timed event, "" for an all-day event."""
    if "T" in (event.start or ""):
        try:
            return datetime.fromisoformat(
                event.start.replace("Z", "+00:00")).strftime("%H:%M")
        except ValueError:
            return ""
    return ""


# ------------------------------------------------------------------ sources
def sample_events() -> list[CalendarEvent]:
    """Built-in sample events (fictional people). Deterministic dates
    around the demo date 2026-12-16, so the demo and tests are stable."""
    return [
        CalendarEvent(
            id="cal-sample-1", title="Daily standup",
            start="2026-12-16T09:30:00", end="2026-12-16T09:45:00",
            description="Quick round of blockers.",
            attendees=["Ana Sharma", "Meera"], source="mock"),
        CalendarEvent(
            id="cal-sample-2", title="Weekly sync with Ana",
            start="2026-12-17T10:00:00", end="2026-12-17T10:30:00",
            description="Ana: I'll send the pricing proposal by Friday.",
            attendees=["Ana Sharma"], source="mock"),
        CalendarEvent(
            id="cal-sample-3", title="Launch planning",
            start="2026-12-18T14:00:00", end="2026-12-18T15:00:00",
            description="Please prepare the launch checklist before Friday.",
            attendees=["Karthik"], source="mock"),
        CalendarEvent(
            id="cal-sample-4", title="Board meeting",
            start="2026-12-21T11:00:00", end="2026-12-21T12:00:00",
            description="Q4 numbers review with the board.",
            attendees=["Ana Sharma", "Ravi Patel"], source="mock"),
    ]


class ICSCalendarConnector:
    """Fetch events from .ics feed URLs (Google's secret iCal address or
    Outlook's published calendar link). Read-only; the URL is the only
    credential, and it comes from the environment."""

    def __init__(self, urls: Optional[list[str]] = None):
        self.urls = urls if urls is not None else [
            u.strip() for u in os.environ.get("KEEPWORD_CALENDAR_ICS_URLS", "").split(",")
            if u.strip()
        ]

    def configured(self) -> bool:
        return bool(self.urls)

    def fetch(self) -> list[CalendarEvent]:
        if not self.configured():
            raise ValueError(
                "No calendar feeds configured: set KEEPWORD_CALENDAR_ICS_URLS "
                "to comma-separated .ics URLs (Google Calendar's secret iCal "
                "address and/or Outlook's published calendar link).")
        events: list[CalendarEvent] = []
        for url in self.urls:
            req = urllib.request.Request(url, headers={"User-Agent": "Keepword/0.3"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                events.extend(parse_ics(resp.read().decode("utf-8", "replace")))
        return events


class GoogleCalendarApiConnector:
    """Google Calendar API v3, read-only (events.list). OAuth access token
    from KEEPWORD_GOOGLE_CALENDAR_TOKEN only — never stored."""

    def __init__(self, token: Optional[str] = None):
        self.token = token or os.environ.get("KEEPWORD_GOOGLE_CALENDAR_TOKEN", "")

    def configured(self) -> bool:
        return bool(self.token)

    def fetch(self, today: Optional[date] = None,
              days: int = 14) -> list[CalendarEvent]:
        if not self.configured():
            raise ValueError(
                "Google Calendar not configured: set "
                "KEEPWORD_GOOGLE_CALENDAR_TOKEN to an OAuth access token "
                "with readonly calendar scope.")
        today = today or date.today()
        start = datetime(today.year, today.month, today.day).isoformat() + "Z"
        end = (datetime(today.year, today.month, today.day)
               + timedelta(days=days)).isoformat() + "Z"
        query = ("?singleEvents=true&orderBy=startTime&maxResults=50"
                 f"&timeMin={urllib.request.quote(start)}"
                 f"&timeMax={urllib.request.quote(end)}")
        req = urllib.request.Request(
            GOOGLE_EVENTS_URL + query,
            headers={"Authorization": "Bearer " + self.token})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        events = []
        for item in data.get("items", []):
            start_raw = item.get("start", {})
            events.append(CalendarEvent(
                id=f"google:{item.get('id', '')}",
                title=item.get("summary", "(no title)"),
                start=start_raw.get("dateTime", start_raw.get("date", "")),
                end=item.get("end", {}).get("dateTime",
                                            item.get("end", {}).get("date", "")),
                description=item.get("description", ""),
                location=item.get("location", ""),
                attendees=[a.get("displayName") or a.get("email", "")
                           for a in item.get("attendees", [])],
                source="google",
            ))
        return events


class OutlookCalendarApiConnector:
    """Microsoft Graph calendarView, read-only. Access token from
    KEEPWORD_OUTLOOK_CALENDAR_TOKEN only — never stored."""

    def __init__(self, token: Optional[str] = None):
        self.token = token or os.environ.get("KEEPWORD_OUTLOOK_CALENDAR_TOKEN", "")

    def configured(self) -> bool:
        return bool(self.token)

    def fetch(self, today: Optional[date] = None,
              days: int = 14) -> list[CalendarEvent]:
        if not self.configured():
            raise ValueError(
                "Outlook calendar not configured: set "
                "KEEPWORD_OUTLOOK_CALENDAR_TOKEN to a Microsoft Graph "
                "access token with Calendars.Read scope.")
        today = today or date.today()
        start = datetime(today.year, today.month, today.day).isoformat()
        end = (datetime(today.year, today.month, today.day)
               + timedelta(days=days)).isoformat()
        query = (f"?startDateTime={urllib.request.quote(start)}"
                 f"&endDateTime={urllib.request.quote(end)}&$top=50")
        req = urllib.request.Request(
            OUTLOOK_EVENTS_URL + query,
            headers={"Authorization": "Bearer " + self.token,
                     "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        events = []
        for item in data.get("value", []):
            attendees = []
            for a in item.get("attendees", []):
                addr = a.get("emailAddress", {})
                attendees.append(addr.get("name") or addr.get("address", ""))
            events.append(CalendarEvent(
                id=f"outlook:{item.get('id', '')}",
                title=item.get("subject", "(no title)"),
                start=item.get("start", {}).get("dateTime", ""),
                end=item.get("end", {}).get("dateTime", ""),
                description=(item.get("body", {}).get("content", "")
                             if isinstance(item.get("body"), dict) else ""),
                location=item.get("location", {}).get("displayName", "")
                if isinstance(item.get("location"), dict) else "",
                attendees=attendees,
                source="outlook",
            ))
        return events


def fetch_calendar_all(today: Optional[date] = None) -> tuple[list[CalendarEvent], list[str]]:
    """Fetch from every configured calendar source.

    Returns (events, notes): notes say which sources were skipped or
    failed, so a missing token never fails the whole run."""
    events: list[CalendarEvent] = []
    notes: list[str] = []
    ics = ICSCalendarConnector()
    if ics.configured():
        try:
            events.extend(ics.fetch())
        except Exception as exc:  # noqa: BLE001 — report, keep going
            notes.append(f"ICS feeds failed: {exc}")
    else:
        notes.append("ICS feeds not configured (KEEPWORD_CALENDAR_ICS_URLS)")
    google = GoogleCalendarApiConnector()
    if google.configured():
        try:
            events.extend(google.fetch(today))
        except Exception as exc:  # noqa: BLE001
            notes.append(f"Google Calendar failed: {exc}")
    else:
        notes.append("Google Calendar not configured (KEEPWORD_GOOGLE_CALENDAR_TOKEN)")
    outlook = OutlookCalendarApiConnector()
    if outlook.configured():
        try:
            events.extend(outlook.fetch(today))
        except Exception as exc:  # noqa: BLE001
            notes.append(f"Outlook calendar failed: {exc}")
    else:
        notes.append("Outlook calendar not configured (KEEPWORD_OUTLOOK_CALENDAR_TOKEN)")
    return events, notes


def events_to_source_items(events: list[CalendarEvent]) -> list[SourceItem]:
    """Calendar events as source items, so commitments written in an
    event's description are extracted as to-dos like any other source."""
    items = []
    for ev in events:
        body = ev.description
        if ev.location:
            body = (body + f"\nLocation: {ev.location}").strip()
        items.append(SourceItem(
            kind=SourceKind.CALENDAR,
            source_id=f"calendar:{ev.source}:{ev.id}",
            sender=", ".join(ev.attendees),
            subject=ev.title,
            body=body,
            received_at=ev.start,
            thread=ev.title,
        ))
    return items
