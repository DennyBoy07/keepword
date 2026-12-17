"""Team / leader view (comparison row 30).

Bond's team view: each person has their own list, and a leader sees
what is slipping across the team. Keepword is local-first and
single-user by default, so the team view is a local, free aggregation:
each teammate keeps their own Keepword store (one folder per person,
e.g. ``~/.keepword/team/ana-sharma/store.json``), and this module reads
them read-only and rolls them up — per-person counts and the items
slipping across the whole team.

No server, no account, no sync: teammates share their store file (or a
folder of them) however they already share files. Nothing is ever sent
or changed by this module — it only reads.
"""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Optional

from .models import Priority, TodoStatus
from .store import Store

DEFAULT_TEAM_DIR = Path.home() / ".keepword" / "team"


def discover_team(team_dir: str | Path | None = None) -> list[tuple[str, Store]]:
    """Every teammate store found under ``team_dir``.

    Each subfolder is one person; the folder name is their name (with
    dashes turned back into spaces, e.g. ``ana-sharma`` -> ``Ana Sharma``).
    A folder without a ``store.json`` is skipped, never an error.
    """
    base = Path(team_dir) if team_dir else Path(
        os.environ.get("KEEPWORD_TEAM_DIR", "")) or DEFAULT_TEAM_DIR
    members: list[tuple[str, Store]] = []
    if not base.exists():
        return members
    for folder in sorted(p for p in base.iterdir() if p.is_dir()):
        store_path = folder / "store.json"
        if not store_path.exists():
            continue
        name = folder.name.replace("-", " ").replace("_", " ").title()
        try:
            members.append((name, Store(store_path)))
        except Exception:
            continue
    return members


def member_summary(name: str, store: Store, today: Optional[date] = None) -> dict:
    """One person's roll-up: open / critical / overdue / done counts."""
    today = today or date.today()
    todos = list(store.todos.values())
    open_todos = [t for t in todos if t.status != TodoStatus.DONE]
    return {
        "name": name,
        "open": len(open_todos),
        "critical": len([t for t in open_todos if t.priority == Priority.P0]),
        "overdue": len([t for t in open_todos if t.is_overdue(today)]),
        "monitoring": len([t for t in open_todos if t.status == TodoStatus.MONITORING]),
        "done": len([t for t in todos if t.status == TodoStatus.DONE]),
        "promises_open": len([p for p in store.promises.values() if not p.fulfilled]),
    }


def team_overview(team_dir: str | Path | None = None,
                  today: Optional[date] = None) -> dict:
    """The leader view: per-person summaries + everything slipping.

    Returns ``{"members": [...], "slipping": [...], "totals": {...}}``;
    each slipping entry is ``{"person", "title", "priority", "due",
    "reason"}`` where reason is "critical" or "overdue".
    """
    today = today or date.today()
    members = discover_team(team_dir)
    summaries = [member_summary(name, store, today) for name, store in members]
    slipping: list[dict] = []
    for name, store in members:
        for t in store.todos.values():
            if t.status == TodoStatus.DONE:
                continue
            reason = ""
            if t.priority == Priority.P0:
                reason = "critical"
            elif t.is_overdue(today):
                reason = "overdue"
            if reason:
                slipping.append({
                    "person": name, "title": t.title,
                    "priority": t.priority.value, "due": t.due or "",
                    "reason": reason,
                })
    slipping.sort(key=lambda s: (s["reason"] != "critical", s["due"]))
    return {
        "members": summaries,
        "slipping": slipping,
        "totals": {
            "people": len(summaries),
            "open": sum(m["open"] for m in summaries),
            "critical": sum(m["critical"] for m in summaries),
            "overdue": sum(m["overdue"] for m in summaries),
        },
    }


def team_slipping(team_dir: str | Path | None = None,
                  days: int = 7, today: Optional[date] = None) -> list[dict]:
    """Items slipping across the team: critical, overdue, or quiet.

    ``days`` reuses the company-brain definition of slipping: a person
    whose open thread has gone quiet for more than ``days`` (see
    ``brain.slipping_people``) — reported per person with their open
    items, so the leader sees who, not just what.
    """
    from .brain import slipping_people

    today = today or date.today()
    out: list[dict] = []
    overview = team_overview(team_dir, today)
    for item in overview["slipping"]:
        out.append(item)
    for name, store in discover_team(team_dir):
        for person in slipping_people(store, days=days, today=today):
            out.append({
                "person": name,
                "title": f"Thread with {person['name']} quiet "
                         f"{person['days_quiet']} day(s) "
                         f"({person['open_todos']} to-do(s), "
                         f"{person['open_promises']} promise(s) open)",
                "priority": "", "due": "",
                "reason": f"quiet {person['days_quiet']} days",
            })
    return out


def format_overview(overview: dict) -> str:
    """One-paragraph-per-person text for the CLI."""
    lines = [f"Team: {overview['totals']['people']} people, "
             f"{overview['totals']['open']} open items "
             f"({overview['totals']['critical']} critical, "
             f"{overview['totals']['overdue']} overdue)"]
    for m in overview["members"]:
        lines.append(f"  {m['name']}: {m['open']} open "
                     f"({m['critical']} critical, {m['overdue']} overdue, "
                     f"{m['monitoring']} monitoring), {m['done']} done, "
                     f"{m['promises_open']} open promise(s)")
    if overview["slipping"]:
        lines.append("Slipping across the team:")
        for s in overview["slipping"]:
            lines.append(f"  [{s['priority'] or '—'}] {s['title']} — "
                         f"{s['person']} ({s['reason']}"
                         f"{', due ' + s['due'] if s['due'] else ''})")
    else:
        lines.append("Nothing slipping.")
    return "\n".join(lines)
