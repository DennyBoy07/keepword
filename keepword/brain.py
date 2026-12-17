"""Company brain: local learning from the store, nothing else.

Bond "learns your work" — who matters, what you're working on, what
you promised. Keepword's brain does the same from its own local store
only: no external calls, no paid models, no network. It counts
interactions, tracks promises both ways, and spots people whose threads
have gone quiet.

A "person" is any name appearing as a to-do owner / owed_by / owed_to,
a promise promisor / promisee, or a calendar attendee. Names are
matched case-insensitively; "Ana" matches "Ana Sharma".
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

from .models import TodoStatus
from .store import Store


# ------------------------------------------------------------------ parsing
def _parse_dt(value: str) -> Optional[datetime]:
    """ISO date or datetime -> aware datetime, or None if unparseable."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _norm(name: str) -> str:
    return " ".join((name or "").strip().lower().split())


def _display_name(names: list[str]) -> str:
    """Most common original casing wins as the display name."""
    counts: dict[str, int] = {}
    for n in names:
        n = " ".join(n.strip().split())
        if n:
            counts[n] = counts.get(n, 0) + 1
    if not counts:
        return ""
    return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]


def _collect_people(store: Store) -> dict[str, dict]:
    """key (lower name) -> {display, count, last, todos, promises, events}."""
    people: dict[str, dict] = {}

    def touch(name: str, when: Optional[datetime]):
        key = _norm(name)
        if not key:
            return
        p = people.setdefault(key, {"names": [], "count": 0, "last": None,
                                    "todos": [], "promises": [], "events": []})
        p["names"].append(name)
        p["count"] += 1
        if when and (p["last"] is None or when > p["last"]):
            p["last"] = when

    for t in store.todos.values():
        when = _parse_dt(t.updated_at) or _parse_dt(t.created_at)
        for name in (t.owner, t.owed_by, t.owed_to):
            touch(name, when)
            if _norm(name):
                people[_norm(name)]["todos"].append(t)
    for p in store.promises.values():
        when = _parse_dt(p.created_at)
        for name in (p.promisor, p.promisee):
            touch(name, when)
            if _norm(name):
                people[_norm(name)]["promises"].append(p)
    for ev in store.events.values():
        when = _parse_dt(ev.start)
        for name in ev.attendees:
            touch(name, when)
            if _norm(name):
                people[_norm(name)]["events"].append(ev)
    for p in people.values():
        p["display"] = _display_name(p["names"])
    return people


def _match_keys(people: dict[str, dict], name: str) -> list[str]:
    """Keys matching `name`: exact first, else any name containing it
    (so 'Ana' finds 'Ana Sharma')."""
    key = _norm(name)
    if not key:
        return []
    if key in people:
        return [key]
    return [k for k in people if key in k or k in key]


# ------------------------------------------------------------------ profiles
def person_profile(store: Store, name: str) -> dict:
    """Everything Keepword knows about one person: how often you
    interact, what each of you promised the other, open to-dos, areas,
    and when you last heard from them."""
    people = _collect_people(store)
    keys = _match_keys(people, name)
    display = _display_name([people[k]["display"] for k in keys]) or name.strip()
    todos: list = []
    promises: list = []
    events: list = []
    count = 0
    last: Optional[datetime] = None
    for k in keys:
        p = people[k]
        count += p["count"]
        todos.extend(p["todos"])
        promises.extend(p["promises"])
        events.extend(p["events"])
        if p["last"] and (last is None or p["last"] > last):
            last = p["last"]
    key_set = set(keys)
    open_todos = [t for t in todos if t.status != TodoStatus.DONE]
    # Promises the user made to them: promisor is "" (the user) or the
    # user is the promisee's counterpart — promisor "" means the user.
    made = [p for p in promises
            if not p.fulfilled and _norm(p.promisor) not in key_set
            and _norm(p.promisee) in key_set]
    owed = [p for p in promises
            if not p.fulfilled and _norm(p.promisor) in key_set]
    areas = sorted({t.area for t in todos if t.area})
    lines = [f"{display} — {count} interaction{'s' if count != 1 else ''} on record."]
    if made:
        lines.append(f"You promised them {len(made)} thing(s) still open.")
    if owed:
        lines.append(f"They promised you {len(owed)} thing(s) still open.")
    if open_todos:
        lines.append(f"{len(open_todos)} open to-do(s) involve them.")
    if last:
        lines.append(f"Last interaction: {last.date().isoformat()}.")
    return {
        "name": display,
        "interactions": count,
        "open_todos": [{"id": t.id, "title": t.title,
                        "status": t.status.value, "due": t.due}
                       for t in open_todos],
        "promises_made": [{"id": p.id, "text": p.text, "due": p.due}
                          for p in made],
        "promises_owed": [{"id": p.id, "text": p.text, "due": p.due}
                          for p in owed],
        "areas": areas,
        "last_seen": last.date().isoformat() if last else "",
        "upcoming_meetings": [{"id": e.id, "title": e.title, "start": e.start}
                              for e in events],
        "summary": " ".join(lines),
    }


def who_matters(store: Store, limit: int = 5) -> list[dict]:
    """People ranked by interaction frequency (then recency)."""
    people = _collect_people(store)
    ranked = sorted(people.values(),
                    key=lambda p: (-p["count"],
                                   -(p["last"].timestamp() if p["last"] else 0)))
    return [{"name": p["display"], "interactions": p["count"],
             "last_seen": p["last"].date().isoformat() if p["last"] else ""}
            for p in ranked[:limit]]


def slipping_people(store: Store, days: int = 7,
                    today: Optional[date] = None) -> list[dict]:
    """People you owe (or who owe you) whose thread has gone quiet for
    more than `days` — the ones most likely to be slipping. Sorted by
    longest silence first."""
    today = today or date.today()
    cutoff = datetime(today.year, today.month, today.day,
                      tzinfo=timezone.utc) - timedelta(days=days)
    people = _collect_people(store)
    slipping = []
    for p in people.values():
        open_items = [t for t in p["todos"] if t.status != TodoStatus.DONE]
        open_promises = [pr for pr in p["promises"] if not pr.fulfilled]
        if not open_items and not open_promises:
            continue
        last = p["last"]
        if last is None or last < cutoff:
            quiet_days = (datetime(today.year, today.month, today.day,
                                  tzinfo=timezone.utc) - last).days \
                if last else None
            slipping.append({
                "name": p["display"],
                "days_quiet": quiet_days,
                "open_todos": len(open_items),
                "open_promises": len(open_promises),
                "last_seen": last.date().isoformat() if last else "",
            })
    slipping.sort(key=lambda s: (s["days_quiet"] is not None,
                                 s["days_quiet"] or 0), reverse=True)
    return slipping


def area_summary(store: Store) -> dict[str, dict]:
    """Per-area roll-up: open / done counts and the people involved."""
    summary: dict[str, dict] = {}
    for t in store.todos.values():
        area = t.area or "(no area)"
        entry = summary.setdefault(area, {"open": 0, "done": 0, "people": set()})
        if t.status == TodoStatus.DONE:
            entry["done"] += 1
        else:
            entry["open"] += 1
        for name in (t.owner, t.owed_by, t.owed_to):
            if _norm(name):
                entry["people"].add(_display_name([name]))
    return {area: {"open": v["open"], "done": v["done"],
                   "people": sorted(v["people"])}
            for area, v in sorted(summary.items())}


def what_matters_now(store: Store, today: Optional[date] = None) -> dict:
    """The company-brain snapshot: who matters most, what areas are
    hot, what's critical/overdue, and what's promised — in one dict
    with a one-paragraph summary."""
    from .models import Priority
    today = today or date.today()
    active = [t for t in store.todos.values()
              if t.status != TodoStatus.DONE]
    p0 = [t for t in active if t.priority == Priority.P0]
    overdue = [t for t in active if t.is_overdue(today)]
    open_promises = [p for p in store.promises.values() if not p.fulfilled]
    areas = area_summary(store)
    top_areas = sorted(areas.items(), key=lambda kv: -kv[1]["open"])[:3]
    people = who_matters(store, limit=5)
    slipping = slipping_people(store, days=7, today=today)
    summary = (
        f"{len(active)} open items ({len(p0)} critical, {len(overdue)} overdue), "
        f"{len(open_promises)} open promises. "
        + (f"Top people: {', '.join(p['name'] for p in people[:3])}. "
           if people else "")
        + (f"Hot areas: {', '.join(a for a, _ in top_areas)}. "
           if top_areas else "")
        + (f"{len(slipping)} people slipping quiet."
           if slipping else "Nobody slipping quiet."))
    return {
        "top_people": people,
        "top_areas": [{"area": a, **v} for a, v in top_areas],
        "p0_open": len(p0),
        "overdue": len(overdue),
        "open_promises": len(open_promises),
        "slipping": slipping,
        "summary": summary,
    }
