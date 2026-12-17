"""Briefs: morning brief, meeting prep, end-of-day summary.

Pure functions over the store — no model call needed. The provider is
only used to polish wording when one is configured.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from .calendar import event_date, event_time_label
from .models import Todo, TodoStatus
from .prioritize import counters
from .store import Store


def _events_today(store: Store, today) -> list:
    return [ev for ev in store.upcoming_events(today, days=0)]


def morning_brief(store: Store, today: Optional[date] = None,
                  provider=None) -> str:
    """What changed overnight, who's waiting on you, what's blocked, what
    to do first — the list in order."""
    today = today or date.today()
    active = store.list_todos("active", today)
    monitoring = store.list_todos("monitoring", today)
    c = counters(list(store.todos.values()), today)
    lines = [f"Good morning — {today.isoformat()}",
             f"Surfaced {c['surfaced']} · Done today {c['done_today']} · "
             f"Cleaned {c['cleaned']} · Monitoring {c['monitoring']}"]
    todays_meetings = _events_today(store, today)
    if todays_meetings:
        lines.append("\nToday's meetings:")
        for ev in todays_meetings:
            when = event_time_label(ev)
            lines.append(f"  • {when + ' ' if when else ''}{ev.title}"
                         f"{' — ' + ', '.join(ev.attendees) if ev.attendees else ''}")
    if not active:
        lines.append("Nothing on your list. You're clear.")
        return "\n".join(lines)
    lines.append("\nDo first:")
    for i, t in enumerate(active[:5], 1):
        due = f" (due {t.due})" if t.due else ""
        lines.append(f"  {i}. [{t.priority.value}] {t.title}{due} — {t.source_ref}")
    waiting = [t for t in monitoring if t.owed_by]
    if waiting:
        lines.append("\nWaiting on others:")
        for t in waiting[:5]:
            lines.append(f"  • {t.owed_by}: {t.title}")
    blocked = [t for t in active if t.is_overdue(today)]
    if blocked:
        lines.append("\nOverdue — needs attention:")
        for t in blocked[:5]:
            lines.append(f"  • {t.title} (was due {t.due})")
    if provider is not None:
        lines.append("\n" + provider.complete(
            "Summarize this morning brief in two warm, direct sentences:\n"
            + "\n".join(lines),
            system="You write short morning briefs. Be direct.",
        ))
    return "\n".join(lines)


def meeting_prep(store: Store, person: str,
                 today: Optional[date] = None) -> str:
    """Who you're meeting, what you discussed last time, what you
    promised them."""
    today = today or date.today()
    name = person.strip().lower()
    related = [t for t in store.todos.values()
               if name in (t.owner or "").lower()
               or name in (t.owed_by or "").lower()
               or name in (t.owed_to or "").lower()
               or name in t.source_ref.lower()
               or name in t.title.lower()]
    promises = [p for p in store.promises.values()
                if name in p.promisor.lower() or name in p.promisee.lower()
                or name in p.text.lower()]
    meetings = [ev for ev in store.upcoming_events(today, days=7)
                if name in ev.title.lower()
                or any(name in a.lower() for a in ev.attendees)
                or name in ev.description.lower()]
    lines = [f"Meeting prep — {person.strip()}"]
    if meetings:
        lines.append("\nUpcoming meetings with them:")
        for ev in meetings:
            d = event_date(ev)
            when = f"{d.isoformat()} {event_time_label(ev)}".strip() if d else ev.start
            lines.append(f"  • {when} — {ev.title}"
                         f"{' @ ' + ev.location if ev.location else ''}")
    if not related and not promises and not meetings:
        lines.append("Nothing on record about this person yet.")
        return "\n".join(lines)
    open_promises = [p for p in promises if not p.fulfilled]
    if open_promises:
        lines.append("\nWhat you promised them (still open):")
        for p in open_promises:
            due = f" — due {p.due}" if p.due else ""
            lines.append(f"  • {p.text}{due}")
    if related:
        lines.append("\nRelated to-dos:")
        for t in sorted(related, key=lambda x: -x.score)[:8]:
            lines.append(f"  • [{t.priority.value}] {t.title} "
                         f"({t.status.value}) — {t.source_ref}")
    return "\n".join(lines)


def evening_summary(store: Store, today: Optional[date] = None,
                    provider=None) -> str:
    """What got done, what didn't and why, where time went, plan for
    tomorrow."""
    today = today or date.today()
    c = counters(list(store.todos.values()), today)
    done = [t for t in store.todos.values() if t.status == TodoStatus.DONE]
    active = store.list_todos("active", today)
    lines = [f"End of day — {today.isoformat()}",
             f"Done today: {c['done_today']} · Still open: {c['surfaced']} · "
             f"Monitoring: {c['monitoring']}"]
    if done:
        lines.append("\nGot done:")
        for t in done[:8]:
            lines.append(f"  • {t.title}")
    if active:
        lines.append("\nStill open (tomorrow's plan, in order):")
        for i, t in enumerate(active[:5], 1):
            due = f" (due {t.due})" if t.due else ""
            lines.append(f"  {i}. [{t.priority.value}] {t.title}{due}")
    else:
        lines.append("\nNothing left open. Clean slate for tomorrow.")
    if provider is not None:
        lines.append("\n" + provider.complete(
            "Turn this end-of-day summary into two encouraging sentences:\n"
            + "\n".join(lines),
            system="You write short end-of-day summaries. Be warm and direct.",
        ))
    return "\n".join(lines)
