"""Routines: the work Keepword does by itself, on a schedule.

Bond runs Daily Briefing, Meeting Prep, the 24h Follow-up Checker,
Evening Shutdown and Weekly Priorities & Goals automatically, plus
custom routines in plain language. Keepword had the underlying
functions (brief / prep / summary) but no scheduler at all — this
module is the scheduler, stdlib only, no cron dependency.

Two ways to run:
- ``run_due_routines(store, now)`` — run everything due right now.
  Call it from a cron job, a scheduled task, or any loop. This is the
  safe, testable entry point.
- ``run_routines_forever(store, ...)`` — a small daemon loop that
  ticks ``run_due_routines`` every minute until stopped.

Routine state lives in its own JSON file (default
``~/.keepword/routines.json``): the routine list, last-run times, and
which events were already prepped / debriefed, so a restart never
re-runs or double-preps.

Approval gate: routines only brief, notify, or draft — they never
send anything. A routine's output is returned (and, when a notifier
is passed, notified); sending still needs a human approval, exactly
like the rest of Keepword.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from .brain import slipping_people, what_matters_now
from .brief import evening_summary, meeting_prep, morning_brief
from .calendar import event_date, event_time_label
from .models import CalendarEvent, Priority, TodoStatus, fingerprint
from .notify import Notifier, notify_focus_aware
from .prioritize import counters
from .store import Store

DEFAULT_ROUTINES_PATH = Path.home() / ".keepword" / "routines.json"

ACTION_NAMES = {
    "morning_brief": "Morning Briefing",
    "meeting_prep": "Meeting Prep",
    "followup_check": "24h Follow-up Checker",
    "evening_summary": "Evening Shutdown",
    "weekly_priorities": "Weekly Priorities & Goals",
    "balls_dropping": "Balls Dropping",
    "goal_chaser": "Goal Chaser",
    "people_slipping": "People Slipping",
    "post_meeting_debrief": "Post-meeting debrief",
    "what_you_said": "What you said you'd do",
}

_WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
             "friday": 4, "saturday": 5, "sunday": 6}


# ------------------------------------------------------------------ defaults
def default_routines() -> list[dict]:
    """The built-in routines, each a plain-language name + schedule +
    action. All enabled by default."""
    return [
        {"id": "daily-briefing", "name": "Daily Briefing",
         "action": "morning_brief",
         "schedule": {"kind": "daily", "time": "08:00", "days": "weekdays"},
         "enabled": True, "last_run": ""},
        {"id": "meeting-prep", "name": "Meeting Prep",
         "action": "meeting_prep",
         "schedule": {"kind": "before_event", "minutes_before": 30},
         "enabled": True, "last_run": ""},
        {"id": "followup-checker", "name": "24h Follow-up Checker",
         "action": "followup_check",
         "schedule": {"kind": "interval", "minutes": 60},
         "enabled": True, "last_run": ""},
        {"id": "evening-shutdown", "name": "Evening Shutdown",
         "action": "evening_summary",
         "schedule": {"kind": "daily", "time": "18:00", "days": "weekdays"},
         "enabled": True, "last_run": ""},
        {"id": "weekly-priorities", "name": "Weekly Priorities & Goals",
         "action": "weekly_priorities",
         "schedule": {"kind": "weekly", "weekday": 0, "time": "08:00"},
         "enabled": True, "last_run": ""},
        {"id": "balls-dropping", "name": "Balls Dropping",
         "action": "balls_dropping",
         "schedule": {"kind": "daily", "time": "09:00", "days": "weekdays"},
         "enabled": True, "last_run": ""},
        {"id": "goal-chaser", "name": "Goal Chaser",
         "action": "goal_chaser",
         "schedule": {"kind": "weekly", "weekday": 0, "time": "08:30"},
         "enabled": True, "last_run": ""},
        {"id": "people-slipping", "name": "People Slipping",
         "action": "people_slipping",
         "schedule": {"kind": "daily", "time": "09:00", "days": "daily"},
         "enabled": True, "last_run": ""},
        {"id": "post-meeting-debrief", "name": "Post-meeting debrief",
         "action": "post_meeting_debrief",
         "schedule": {"kind": "after_event", "within_minutes": 60},
         "enabled": True, "last_run": ""},
        {"id": "what-you-said", "name": "What you said you'd do",
         "action": "what_you_said",
         "schedule": {"kind": "daily", "time": "17:00", "days": "daily"},
         "enabled": True, "last_run": ""},
    ]


# ------------------------------------------------------------------ state io
def _default_state() -> dict:
    return {"routines": default_routines(),
            "prepped_events": [], "debriefed_events": []}


def load_state(path: Optional[str | Path] = None) -> dict:
    """Load routine state; a missing or corrupt file seeds the
    built-ins (and saves them, so the file exists afterwards)."""
    path = Path(path) if path else DEFAULT_ROUTINES_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        routines = data.get("routines") or default_routines()
        return {"routines": routines,
                "prepped_events": data.get("prepped_events", []),
                "debriefed_events": data.get("debriefed_events", [])}
    except (OSError, json.JSONDecodeError, AttributeError):
        state = _default_state()
        save_state(state, path)
        return state


def save_state(state: dict, path: Optional[str | Path] = None) -> None:
    path = Path(path) if path else DEFAULT_ROUTINES_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True),
                   encoding="utf-8")
    tmp.replace(path)


def list_routines(path: Optional[str | Path] = None) -> list[dict]:
    return load_state(path)["routines"]


def _set_enabled(path: Optional[str | Path], routine_id: str,
                 enabled: bool) -> bool:
    state = load_state(path)
    for r in state["routines"]:
        if r["id"] == routine_id:
            r["enabled"] = enabled
            save_state(state, path)
            return True
    return False


def enable_routine(path: Optional[str | Path], routine_id: str) -> bool:
    return _set_enabled(path, routine_id, True)


def disable_routine(path: Optional[str | Path], routine_id: str) -> bool:
    return _set_enabled(path, routine_id, False)


def add_routine(path: Optional[str | Path], text: str) -> dict:
    """Add a custom routine from plain language (see parse_routine)."""
    routine = parse_routine(text)
    state = load_state(path)
    state["routines"] = [r for r in state["routines"]
                         if r["id"] != routine["id"]]
    state["routines"].append(routine)
    save_state(state, path)
    return routine


# ------------------------------------------------------------------ parsing
_TIME_RE = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", re.IGNORECASE)


def _parse_clock(text: str) -> str:
    """'9am' / '9:30 pm' / '14:00' -> 'HH:MM'. Default 08:00."""
    m = re.search(r"\bat\s+" + _TIME_RE.pattern, text, re.IGNORECASE)
    if not m:
        m = _TIME_RE.search(text)
    if not m:
        return "08:00"
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = (m.group(3) or "").lower()
    if ampm == "pm" and hour < 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}"


def _action_for(text: str) -> str:
    """Keyword -> action key. Checked in priority order."""
    if "debrief" in text:
        return "post_meeting_debrief"
    if "prep" in text:
        return "meeting_prep"
    if "follow" in text:
        return "followup_check"
    if "shutdown" in text or "evening" in text:
        return "evening_summary"
    if "balls dropping" in text or "dropping" in text:
        return "balls_dropping"
    if "goal" in text:
        return "goal_chaser"
    if "slipping" in text:
        return "people_slipping"
    if "what you said" in text or "what i said" in text or "said you" in text:
        return "what_you_said"
    if "priorities" in text:
        return "weekly_priorities"
    if "summary" in text:
        return "evening_summary"
    return "morning_brief"


def parse_routine(text: str) -> dict:
    """Plain language -> a routine dict.

    Understands e.g.:
    - "every weekday at 9am brief me"
    - "every monday at 8am weekly priorities"
    - "every hour check follow-ups"
    - "30 minutes before meetings prep me"
    - "every day at 6pm evening shutdown"
    Raises ValueError when no schedule can be understood.
    """
    low = " ".join(text.strip().lower().split())
    if not low:
        raise ValueError("Empty routine — say when and what, e.g. "
                         "'every weekday at 9am brief me'.")
    action = _action_for(low)
    clock = _parse_clock(low)
    minutes_before = 30
    m = re.search(r"(\d+)\s*(?:min|minutes?)\s+before", low)
    if m:
        minutes_before = int(m.group(1))
    if "before" in low and ("meeting" in low or "prep" in low):
        schedule: dict = {"kind": "before_event",
                          "minutes_before": minutes_before}
    elif "after" in low and "meeting" in low:
        schedule = {"kind": "after_event", "within_minutes": 60}
    elif "hourly" in low or "every hour" in low:
        schedule = {"kind": "interval", "minutes": 60}
    elif (m := re.search(r"every\s+(\d+)\s*hours?", low)):
        schedule = {"kind": "interval", "minutes": int(m.group(1)) * 60}
    elif (m := re.search(r"every\s+(\d+)\s*(?:min|minutes?)", low)):
        schedule = {"kind": "interval", "minutes": int(m.group(1))}
    elif "weekday" in low:
        schedule = {"kind": "daily", "time": clock, "days": "weekdays"}
    elif "every day" in low or "daily" in low:
        schedule = {"kind": "daily", "time": clock, "days": "daily"}
    else:
        weekday = next((wd for name, wd in _WEEKDAYS.items()
                        if name in low), None)
        if weekday is not None:
            schedule = {"kind": "weekly", "weekday": weekday, "time": clock}
        elif re.search(r"\bat\s+\d", low) or _TIME_RE.search(low):
            schedule = {"kind": "daily", "time": clock, "days": "daily"}
        else:
            raise ValueError(
                "Couldn't understand the schedule in "
                f"{text!r} — try e.g. 'every weekday at 9am brief me'.")
    rid = "custom-" + fingerprint(low)[:12]
    return {"id": rid, "name": f"Custom — {ACTION_NAMES[action]}",
            "action": action, "schedule": schedule,
            "enabled": True, "last_run": "", "source_text": text.strip()}


# ------------------------------------------------------------------ due logic
def _parse_iso(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _last_occurrence(schedule: dict, now: datetime) -> Optional[datetime]:
    """Most recent scheduled time at or before `now`, or None."""
    kind = schedule.get("kind")
    if kind == "interval":
        return None  # interval due-ness is computed from last_run
    time_str = schedule.get("time", "08:00")
    hour, _, minute = time_str.partition(":")
    try:
        hh, mm = int(hour), int(minute or 0)
    except ValueError:
        return None
    days = schedule.get("days", "daily")
    if kind == "daily":
        wanted = set(range(7)) if days == "daily" else set(range(5))
        if isinstance(days, list):
            wanted = set(days)
    elif kind == "weekly":
        wanted = {int(schedule.get("weekday", 0))}
    else:
        return None
    for back in range(8):
        d = now.date() - timedelta(days=back)
        if d.weekday() not in wanted:
            continue
        cand = datetime(d.year, d.month, d.day, hh, mm, tzinfo=timezone.utc)
        if cand <= now:
            return cand
    return None


def _event_start(ev: CalendarEvent) -> Optional[datetime]:
    return _parse_iso(ev.start)


def _event_end(ev: CalendarEvent) -> Optional[datetime]:
    end = _parse_iso(ev.end)
    if end is not None:
        return end
    start = _event_start(ev)
    return start + timedelta(hours=1) if start else None


def _due_daily_weekly(routine: dict, now: datetime) -> bool:
    """Due when today's scheduled time has passed and the routine has
    not run since it. A missed slot does not fire on a later day —
    weekday routines never fire on a weekend, weekly ones never fire
    on the wrong day."""
    occ = _last_occurrence(routine["schedule"], now)
    if occ is None or occ.date() != now.date():
        return False
    last = _parse_iso(routine.get("last_run", ""))
    return last is None or last < occ


def _due_interval(routine: dict, now: datetime) -> bool:
    minutes = int(routine["schedule"].get("minutes", 60))
    last = _parse_iso(routine.get("last_run", ""))
    if last is None:
        return True
    return (now - last) >= timedelta(minutes=minutes)


# ------------------------------------------------------------------ actions
def _action_followup_check(store: Store, now: datetime,
                           context: Optional[dict] = None) -> str:
    today = now.date()
    overdue = [t for t in store.list_todos("active", today)
               if t.is_overdue(today)]
    past_promises = [p for p in store.promises.values()
                     if not p.fulfilled and p.due
                     and _parse_iso(p.due) is not None
                     and _parse_iso(p.due).date() < today]
    cutoff = now - timedelta(hours=24)
    stale = [t for t in store.list_todos("monitoring", today)
             if (_parse_iso(t.updated_at) or now) < cutoff]
    lines = ["24h Follow-up Checker"]
    if not overdue and not past_promises and not stale:
        lines.append("Nothing overdue or unanswered in the last 24h.")
        return "\n".join(lines)
    if overdue:
        lines.append("\nOverdue to-dos:")
        for t in overdue[:8]:
            lines.append(f"  • {t.title} (was due {t.due}) — {t.source_ref}")
    if past_promises:
        lines.append("\nPromises past due:")
        for p in past_promises[:8]:
            lines.append(f"  • {p.text} — {p.promisor or 'you'} promised, due {p.due}")
    if stale:
        lines.append("\nWaiting on others, silent >24h:")
        for t in stale[:8]:
            lines.append(f"  • {t.owed_by}: {t.title}")
    return "\n".join(lines)


def _action_weekly_priorities(store: Store, now: datetime,
                              context: Optional[dict] = None) -> str:
    today = now.date()
    active = store.list_todos("active", today)
    c = counters(list(store.todos.values()), today)
    lines = [f"Weekly Priorities & Goals — week of {today.isoformat()}",
             f"Open: {c['surfaced']} · Monitoring: {c['monitoring']}"]
    if active:
        lines.append("\nTop priorities this week:")
        for i, t in enumerate(active[:5], 1):
            due = f" (due {t.due})" if t.due else ""
            lines.append(f"  {i}. [{t.priority.value}] {t.title}{due}")
    open_promises = [p for p in store.promises.values() if not p.fulfilled]
    if open_promises:
        lines.append(f"\n{len(open_promises)} open promise(s) to keep.")
    return "\n".join(lines)


def _action_balls_dropping(store: Store, now: datetime,
                           context: Optional[dict] = None) -> str:
    today = now.date()
    active = store.list_todos("active", today)
    p0 = [t for t in active if t.priority == Priority.P0]
    overdue = [t for t in active if t.is_overdue(today)]
    past = [p for p in store.promises.values()
            if not p.fulfilled and p.due
            and _parse_iso(p.due) is not None
            and _parse_iso(p.due).date() < today]
    lines = ["Balls Dropping — what needs you right now"]
    if not p0 and not overdue and not past:
        lines.append("Nothing critical or overdue. Nothing dropping.")
        return "\n".join(lines)
    for t in p0[:5]:
        lines.append(f"  • [P0] {t.title} — {t.source_ref}")
    for t in overdue[:5]:
        if t not in p0:
            lines.append(f"  • Overdue: {t.title} (was due {t.due})")
    for p in past[:5]:
        lines.append(f"  • Promise past due: {p.text} (due {p.due})")
    return "\n".join(lines)


def _action_goal_chaser(store: Store, now: datetime,
                        context: Optional[dict] = None) -> str:
    today = now.date()
    c = counters(list(store.todos.values()), today)
    top = [t for t in store.list_todos("active", today)
           if t.priority in (Priority.P0, Priority.P1)][:5]
    lines = [f"Goal Chaser — {today.isoformat()}",
             f"Done today: {c['done_today']} · Still open: {c['surfaced']}"]
    if top:
        lines.append("\nChase these first (P0/P1):")
        for i, t in enumerate(top, 1):
            due = f" (due {t.due})" if t.due else ""
            lines.append(f"  {i}. [{t.priority.value}] {t.title}{due}")
    else:
        lines.append("\nNo P0/P1 items open — goals are on track.")
    return "\n".join(lines)


def _action_people_slipping(store: Store, now: datetime,
                            context: Optional[dict] = None) -> str:
    slipping = slipping_people(store, days=7, today=now.date())
    lines = ["People Slipping — threads gone quiet >7 days"]
    if not slipping:
        lines.append("Nobody slipping quiet.")
        return "\n".join(lines)
    for s in slipping[:8]:
        lines.append(f"  • {s['name']} — quiet {s['days_quiet']} days, "
                     f"{s['open_todos']} open to-do(s), "
                     f"{s['open_promises']} open promise(s)")
    return "\n".join(lines)


def _action_what_you_said(store: Store, now: datetime,
                          context: Optional[dict] = None) -> str:
    mine = [p for p in store.promises.values()
            if not p.fulfilled and not p.promisor]
    owed_todos = [t for t in store.todos.values()
                  if t.status == TodoStatus.ACTIVE and t.owed_to]
    lines = ["What you said you'd do — still open"]
    if not mine and not owed_todos:
        lines.append("Nothing you promised is still open.")
        return "\n".join(lines)
    for p in mine[:8]:
        due = f" — due {p.due}" if p.due else ""
        lines.append(f"  • {p.text}{due}")
    for t in owed_todos[:8]:
        lines.append(f"  • {t.title} — you owe {t.owed_to}")
    return "\n".join(lines)


def _action_meeting_prep(store: Store, now: datetime,
                         context: Optional[dict] = None) -> str:
    ev = (context or {}).get("event")
    if ev is not None:
        people = list(ev.attendees) or [ev.title]
        parts = [meeting_prep(store, person, today=now.date())
                 for person in people]
        return "\n\n".join(parts)
    upcoming = store.upcoming_events(now.date(), days=1)
    if not upcoming:
        return "Meeting Prep — no upcoming meeting to prep for."
    ev = upcoming[0]
    people = list(ev.attendees) or [ev.title]
    parts = [meeting_prep(store, person, today=now.date())
             for person in people]
    return "\n\n".join(parts)


def _action_post_meeting_debrief(store: Store, now: datetime,
                                context: Optional[dict] = None) -> str:
    ev = (context or {}).get("event")
    if ev is None:
        return "Post-meeting debrief — no meeting just ended."
    when = event_time_label(ev)
    d = event_date(ev)
    lines = [f"Post-meeting debrief — {ev.title}"
             + (f" ({d.isoformat()} {when})" if d else "")]
    if ev.attendees:
        lines.append("With: " + ", ".join(ev.attendees))
    names = [a.lower() for a in ev.attendees]
    related = [t for t in store.todos.values()
               if t.status != TodoStatus.DONE
               and (any(n in (t.owner or "").lower()
                        or n in (t.owed_by or "").lower()
                        or n in (t.owed_to or "").lower()
                        or n in t.source_ref.lower() for n in names)
                    or ev.title.lower() in t.title.lower())]
    if related:
        lines.append("\nOpen items tied to this meeting:")
        for t in related[:8]:
            lines.append(f"  • [{t.priority.value}] {t.title} "
                         f"({t.status.value}) — {t.source_ref}")
    else:
        lines.append("\nNo open items tied to this meeting.")
    open_promises = [p for p in store.promises.values()
                     if not p.fulfilled and any(
                         n in p.promisor.lower() or n in p.promisee.lower()
                         for n in names)]
    if open_promises:
        lines.append("\nOpen promises with them:")
        for p in open_promises[:5]:
            lines.append(f"  • {p.text}" + (f" — due {p.due}" if p.due else ""))
    return "\n".join(lines)


ACTIONS = {
    "morning_brief": lambda s, n, c=None: morning_brief(s, today=n.date()),
    "evening_summary": lambda s, n, c=None: evening_summary(s, today=n.date()),
    "meeting_prep": _action_meeting_prep,
    "followup_check": _action_followup_check,
    "weekly_priorities": _action_weekly_priorities,
    "balls_dropping": _action_balls_dropping,
    "goal_chaser": _action_goal_chaser,
    "people_slipping": _action_people_slipping,
    "post_meeting_debrief": _action_post_meeting_debrief,
    "what_you_said": _action_what_you_said,
}


# ------------------------------------------------------------------ runner
def _run_one(store: Store, routine: dict, now: datetime,
             context: Optional[dict] = None) -> dict:
    """Run one routine's action; never raises — failures are reported."""
    fn = ACTIONS.get(routine["action"])
    if fn is None:
        return {"routine_id": routine["id"], "name": routine["name"],
                "action": routine["action"], "at": now.isoformat(),
                "ok": False, "result": "",
                "error": f"Unknown action {routine['action']!r}"}
    try:
        result = fn(store, now, context)
    except Exception as exc:  # noqa: BLE001 — report, keep the loop alive
        return {"routine_id": routine["id"], "name": routine["name"],
                "action": routine["action"], "at": now.isoformat(),
                "ok": False, "result": "", "error": str(exc)}
    return {"routine_id": routine["id"], "name": routine["name"],
            "action": routine["action"], "at": now.isoformat(),
            "ok": True, "result": result, "error": ""}


def run_due_routines(store: Store, now: Optional[datetime] = None,
                     routines_path: Optional[str | Path] = None,
                     notifier: Optional[Notifier] = None) -> list[dict]:
    """Run every enabled routine that is due at `now`.

    Returns one result dict per run: routine id/name/action, the text
    produced, and ok/error. Nothing is sent anywhere — results are
    returned, and (only when a notifier is passed) a notification is
    raised for each run. A failed routine never stops the others."""
    from .focus import check_focus_expiry
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    state = load_state(routines_path)
    check_focus_expiry(store, notifier=notifier, now=now)
    results: list[dict] = []
    changed = False
    prepped = set(state.get("prepped_events", []))
    debriefed = set(state.get("debriefed_events", []))

    for routine in state["routines"]:
        if not routine.get("enabled", True):
            continue
        kind = routine["schedule"].get("kind")
        if kind in ("daily", "weekly"):
            if _due_daily_weekly(routine, now):
                results.append(_run_one(store, routine, now))
                routine["last_run"] = now.isoformat()
                changed = True
        elif kind == "interval":
            if _due_interval(routine, now):
                results.append(_run_one(store, routine, now))
                routine["last_run"] = now.isoformat()
                changed = True
        elif kind == "before_event":
            window = int(routine["schedule"].get("minutes_before", 30))
            for ev in store.events.values():
                start = _event_start(ev)
                if start is None or ev.id in prepped:
                    continue
                if now < start <= now + timedelta(minutes=window):
                    results.append(_run_one(store, routine, now,
                                            {"event": ev}))
                    prepped.add(ev.id)
                    changed = True
        elif kind == "after_event":
            window = int(routine["schedule"].get("within_minutes", 60))
            for ev in store.events.values():
                end = _event_end(ev)
                if end is None or ev.id in debriefed:
                    continue
                if now - timedelta(minutes=window) <= end <= now:
                    results.append(_run_one(store, routine, now,
                                            {"event": ev}))
                    debriefed.add(ev.id)
                    changed = True
    if changed:
        state["prepped_events"] = sorted(prepped)
        state["debriefed_events"] = sorted(debriefed)
        save_state(state, routines_path)
    if notifier is not None:
        for r in results:
            if r["ok"]:
                notify_focus_aware(
                    store, f"Routine: {r['name']}",
                    r["result"][:300], urgent=False, notifier=notifier,
                    now=now)
    return results


def run_routines_forever(store: Store,
                         routines_path: Optional[str | Path] = None,
                         poll_seconds: int = 60,
                         stop_after: Optional[float] = None,
                         notifier: Optional[Notifier] = None) -> dict:
    """Daemon loop: tick ``run_due_routines`` every `poll_seconds`
    seconds until stopped (Ctrl-C) or `stop_after` seconds have passed
    (used by tests). Returns how many ticks ran and results seen."""
    started = time.monotonic()
    ticks = 0
    total_results = 0
    try:
        while True:
            results = run_due_routines(store, routines_path=routines_path,
                                       notifier=notifier)
            ticks += 1
            total_results += len(results)
            if stop_after is not None and time.monotonic() - started >= stop_after:
                break
            time.sleep(poll_seconds)
    except KeyboardInterrupt:
        pass
    return {"ticks": ticks, "results": total_results,
            "detail": f"Routine loop ran {ticks} tick(s), "
                      f"{total_results} routine run(s)."}
