"""Local JSON store: the to-do list, promises, drafts, and history.

One human-readable file on the user's machine. Items are merged by
source fingerprint so re-ingesting the same message never duplicates a
to-do; completion evidence can check items off; every change is logged
to history.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from .models import CalendarEvent, DraftAction, Priority, Promise, Todo, TodoStatus, _now_iso
from .prioritize import prioritize


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.todos: dict[str, Todo] = {}
        self.promises: dict[str, Promise] = {}
        self.drafts: dict[str, DraftAction] = {}
        self.events: dict[str, CalendarEvent] = {}
        self.history: list[dict] = []
        # Focus mode (see focus.py): ISO end time + queued notifications.
        self.focus_until: str = ""
        self.held_notifications: list[dict] = []
        # Undo stack (see undo()): inverse ops, newest last, capped at 50.
        self.undo_stack: list[dict] = []
        self.load()

    # ------------------------------------------------------------ io
    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        for d in data.get("todos", []):
            try:
                t = Todo.from_dict(d)
                self.todos[t.id] = t
            except Exception:
                continue
        for d in data.get("promises", []):
            try:
                p = Promise.from_dict(d)
                self.promises[p.id] = p
            except Exception:
                continue
        for d in data.get("drafts", []):
            try:
                dr = DraftAction.from_dict(d)
                self.drafts[dr.id] = dr
            except Exception:
                continue
        for d in data.get("events", []):
            try:
                ev = CalendarEvent.from_dict(d)
                self.events[ev.id] = ev
            except Exception:
                continue
        self.history = data.get("history", [])
        self.focus_until = data.get("focus_until", "") or ""
        self.held_notifications = data.get("held_notifications", []) or []
        self.undo_stack = data.get("undo_stack", []) or []

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "todos": [t.to_dict() for t in self.todos.values()],
            "promises": [p.to_dict() for p in self.promises.values()],
            "drafts": [d.to_dict() for d in self.drafts.values()],
            "events": [e.to_dict() for e in self.events.values()],
            "history": self.history[-500:],
            "focus_until": self.focus_until,
            "held_notifications": self.held_notifications[-100:],
            "undo_stack": self.undo_stack[-50:],
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)

    # ------------------------------------------------------------ log
    def log(self, event: str, detail: str = "", reason: str = "") -> None:
        """Append a history entry. `reason` is the shown reasoning for
        the change (e.g. why an item was checked off) — the CLI can
        display it next to the item."""
        entry = {
            "at": _now_iso(), "event": event, "detail": detail,
        }
        if reason:
            entry["reason"] = reason
        self.history.append(entry)

    # ------------------------------------------------------------ undo
    _UNDO_FIELDS = ("status", "priority", "due", "due_label", "owed_by",
                    "owed_to", "owner", "snoozed_until", "done_at",
                    "done_reason", "score")

    def _snapshot(self, todo: Todo) -> dict:
        snap = {}
        for f in self._UNDO_FIELDS:
            v = getattr(todo, f)
            snap[f] = v.value if hasattr(v, "value") else v
        return snap

    def _push_undo(self, op: str, todo_id: str, title: str,
                   before: Optional[dict] = None,
                   todo_dict: Optional[dict] = None,
                   promises_fulfilled: Optional[list[str]] = None) -> None:
        """Record the inverse of a mutation so undo() can revert it.
        Kept to the last 50 ops."""
        entry: dict = {
            "op": op, "todo_id": todo_id, "title": title,
            "at": _now_iso(),
            "label": f"{op} — {title}",
        }
        if before is not None:
            entry["before"] = before
        if todo_dict is not None:
            entry["todo"] = todo_dict
        if promises_fulfilled:
            entry["promises_fulfilled"] = list(promises_fulfilled)
        self.undo_stack.append(entry)
        del self.undo_stack[:-50]

    def undo(self) -> dict:
        """Revert the most recent check-off / snooze / status change /
        priority change / delete. Returns what was reverted."""
        if not self.undo_stack:
            return {"ok": False, "detail": "Nothing to undo."}
        entry = self.undo_stack.pop()
        op = entry.get("op", "")
        todo_id = entry.get("todo_id", "")
        if op == "delete":
            restored = Todo.from_dict(entry["todo"])
            self.todos[restored.id] = restored
            self.log("undone", f"restored deleted item: {restored.title}")
            self.save()
            return {"ok": True, "op": op, "todo_id": restored.id,
                    "title": restored.title,
                    "detail": f"Restored deleted item: {restored.title}"}
        todo = self.todos.get(todo_id)
        if todo is None:
            return {"ok": False, "op": op, "todo_id": todo_id,
                    "detail": "Item no longer exists, cannot undo."}
        before = entry.get("before", {})
        for f, v in before.items():
            if f == "status":
                todo.status = TodoStatus(v)
            elif f == "priority":
                todo.priority = Priority(v)
            else:
                setattr(todo, f, v)
        todo.updated_at = _now_iso()
        for pid in entry.get("promises_fulfilled", []):
            p = self.promises.get(pid)
            if p is not None:
                p.fulfilled = False
        self.log("undone", entry.get("label", op))
        self.save()
        return {"ok": True, "op": op, "todo_id": todo_id,
                "title": todo.title,
                "detail": f"Reverted {entry.get('label', op)}"}

    def done_items_with_reasons(self) -> list[dict]:
        """Done items with the reason each was checked off — what the
        CLI shows so the user can see *why* something is done."""
        done = [t for t in self.todos.values()
                if t.status == TodoStatus.DONE]
        done.sort(key=lambda t: t.done_at or "", reverse=True)
        return [{"id": t.id, "title": t.title,
                 "done_at": t.done_at,
                 "done_reason": t.done_reason or "Marked done"}
                for t in done]

    # ------------------------------------------------------------ merge
    def merge_todos(self, new_todos: list[Todo], today: Optional[date] = None) -> dict:
        """Merge freshly extracted to-dos. Returns counts of added/updated.
        Same id (same fingerprint) = same item: update its due/reason but
        keep the user's status (done stays done, snoozed stays snoozed)."""
        today = today or date.today()
        added, updated = 0, 0
        for todo in new_todos:
            existing = self.todos.get(todo.id)
            if existing is None:
                self.todos[todo.id] = todo
                added += 1
                self.log("surfaced", todo.title)
            else:
                if existing.status == TodoStatus.DONE:
                    continue  # done stays done
                changed = False
                if todo.due and todo.due != existing.due:
                    existing.due = todo.due
                    changed = True
                if changed:
                    existing.updated_at = _now_iso()
                    updated += 1
        # Note: reason/source stay with the FIRST evidence (the link back),
        # so the displayed reason always matches the displayed source.
        self.reprioritize(today)
        return {"added": added, "updated": updated}

    def merge_promises(self, new_promises: list[Promise]) -> dict:
        added = 0
        for p in new_promises:
            if p.id not in self.promises:
                self.promises[p.id] = p
                added += 1
        return {"added": added}

    def merge_events(self, new_events: list[CalendarEvent]) -> dict:
        """Merge calendar events by id. Re-syncing never duplicates an
        event; updated details (time, title) overwrite the stored copy."""
        added, updated = 0, 0
        for ev in new_events:
            if ev.id not in self.events:
                self.events[ev.id] = ev
                added += 1
            elif self.events[ev.id] != ev:
                self.events[ev.id] = ev
                updated += 1
        return {"added": added, "updated": updated}

    def upcoming_events(self, today: Optional[date] = None,
                        days: int = 7) -> list[CalendarEvent]:
        """Events starting today through the next `days` days, in order."""
        from .calendar import event_date
        today = today or date.today()
        end = today + timedelta(days=days)
        upcoming = []
        for ev in self.events.values():
            d = event_date(ev)
            if d is not None and today <= d <= end:
                upcoming.append(ev)
        return sorted(upcoming, key=lambda e: (e.start or "", e.title.lower()))

    def reprioritize(self, today: Optional[date] = None) -> None:
        ordered = prioritize(list(self.todos.values()), today)
        # prioritize() returns order; keep dict keyed by id (order is
        # applied at read time by list_todos anyway).
        for t in ordered:
            self.todos[t.id] = t

    # ------------------------------------------------------------ views
    def list_todos(self, view: str = "active",
                   today: Optional[date] = None) -> list[Todo]:
        """Views: active / monitoring / snoozed / history / all."""
        today = today or date.today()
        want = {
            "active": TodoStatus.ACTIVE,
            "monitoring": TodoStatus.MONITORING,
            "snoozed": TodoStatus.SNOOZED,
            "history": TodoStatus.DONE,
        }.get(view)
        if view == "all":
            items = list(self.todos.values())
        elif want is not None:
            items = [t for t in self.todos.values() if t.status == want]
        else:
            items = [t for t in self.todos.values() if t.status == TodoStatus.ACTIVE]
        return prioritize(items, today)

    def get_todo(self, todo_id: str) -> Optional[Todo]:
        return self.todos.get(todo_id)

    def search_todos(self, query: str, today: Optional[date] = None) -> list[Todo]:
        q = query.lower()
        hits = [t for t in self.todos.values()
                if q in t.title.lower() or q in t.area.lower()
                or q in t.source_ref.lower() or q in (t.owner or "").lower()
                or q in (t.owed_by or "").lower()]
        return prioritize(hits, today)

    # ------------------------------------------------------------ actions
    def complete_todo(self, todo_id: str, reason: str = "") -> bool:
        """Mark done. This is a local state change only — it never tells
        an external system anything. External check-off needs a draft +
        approval (see approval.py)."""
        todo = self.todos.get(todo_id)
        if todo is None or todo.status == TodoStatus.DONE:
            return False
        self._push_undo("complete", todo_id, todo.title,
                        before=self._snapshot(todo))
        todo.status = TodoStatus.DONE
        todo.done_at = _now_iso()
        todo.done_reason = reason or "Marked done"
        todo.updated_at = _now_iso()
        fulfilled: list[str] = []
        for p in self.promises.values():
            if p.todo_id == todo_id and not p.fulfilled:
                p.fulfilled = True
                fulfilled.append(p.id)
        # Record which promises this check-off fulfilled, so undo() can
        # un-fulfil exactly those.
        if fulfilled and self.undo_stack:
            self.undo_stack[-1]["promises_fulfilled"] = fulfilled
        self.log("done", todo.title, reason=todo.done_reason)
        self.save()
        return True

    def snooze_todo(self, todo_id: str, until: str) -> bool:
        todo = self.todos.get(todo_id)
        if todo is None:
            return False
        self._push_undo("snooze", todo_id, todo.title,
                        before=self._snapshot(todo))
        todo.status = TodoStatus.SNOOZED
        todo.snoozed_until = until
        todo.updated_at = _now_iso()
        self.log("snoozed", f"{todo.title} until {until}")
        self.save()
        return True

    def delegate_todo(self, todo_id: str, to: str) -> bool:
        """Move to Monitoring (waiting on someone else). The hand-off
        message itself is a draft that needs approval — see approval.py."""
        todo = self.todos.get(todo_id)
        if todo is None:
            return False
        self._push_undo("delegate", todo_id, todo.title,
                        before=self._snapshot(todo))
        todo.status = TodoStatus.MONITORING
        todo.owed_by = to
        todo.updated_at = _now_iso()
        self.log("delegated", f"{todo.title} → {to}")
        self.save()
        return True

    def set_priority(self, todo_id: str, priority, reason: str = "") -> bool:
        """Change a to-do's priority band (undoable). `priority` is a
        Priority or a "P0"–"P3" string. Note: the list re-bands on read
        from the urgency score (see prioritize.py), so an explicit band
        is a hint that only sticks while the score agrees — except P0,
        which is never downgraded below a score of 55."""
        todo = self.todos.get(todo_id)
        if todo is None:
            return False
        if isinstance(priority, str):
            priority = Priority(priority)
        if todo.priority == priority:
            return False
        self._push_undo("priority", todo_id, todo.title,
                        before=self._snapshot(todo))
        todo.priority = priority
        todo.updated_at = _now_iso()
        self.log("priority", f"{todo.title} → {priority.value}",
                 reason=reason)
        self.save()
        return True

    def delete_todo(self, todo_id: str) -> bool:
        """Delete a to-do (undoable — undo() restores it whole)."""
        todo = self.todos.get(todo_id)
        if todo is None:
            return False
        self._push_undo("delete", todo_id, todo.title,
                        todo_dict=todo.to_dict())
        del self.todos[todo_id]
        self.log("deleted", todo.title)
        self.save()
        return True

    def check_completion_evidence(self, texts: list[str]) -> list[str]:
        """If a new message says a to-do is done ("sent the report",
        "shared the deck"), check it off with the evidence as the reason.
        Returns the ids checked off."""
        done_ids: list[str] = []
        for text in texts:
            low = text.lower()
            for todo in list(self.todos.values()):
                if todo.status != TodoStatus.ACTIVE:
                    continue
                title_words = [w for w in todo.title.lower().split() if len(w) > 3]
                key = title_words[-1] if title_words else ""
                if key and ("sent " in low or "shared " in low or "done" in low or "finished" in low) \
                        and key in low:
                    self.complete_todo(todo.id, reason="Completion evidence: " + text[:120])
                    done_ids.append(todo.id)
        return done_ids
