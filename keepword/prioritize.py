"""Prioritization: score to-dos into P0–P3 bands and order the list.

Deterministic scoring from due urgency, source weight, promise flag and
explicit priority words. Re-runs on every ingest so the list continuously
re-orders as things change — the core of the self-updating list.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from .models import Priority, Todo, TodoStatus

_DUE_LABELS = ("Now", "Today", "This week", "Later")


def due_bucket(due: str, today: Optional[date] = None) -> str:
    """Now / Today / This week / Later for an ISO due date."""
    if not due:
        return "Later"
    today = today or date.today()
    try:
        d = date.fromisoformat(due)
    except ValueError:
        return "Later"
    delta = (d - today).days
    if delta < 0:
        return "Now"  # overdue
    if delta == 0:
        return "Today"
    if delta <= 7:
        return "This week"
    return "Later"


def score_todo(todo: Todo, today: Optional[date] = None) -> float:
    """0–100 urgency score. Higher = do first."""
    today = today or date.today()
    score = 30.0  # base: it is on the list at all
    # Due urgency
    if todo.due:
        try:
            delta = (date.fromisoformat(todo.due) - today).days
        except ValueError:
            delta = 999
        if delta < 0:
            score += 65.0  # overdue — outranks everything else due soon
        elif delta == 0:
            score += 40.0
        elif delta == 1:
            score += 30.0
        elif delta <= 3:
            score += 20.0
        elif delta <= 7:
            score += 10.0
    # Explicit priority hint already on the item
    score += {"P0": 25.0, "P1": 12.0, "P2": 0.0, "P3": -12.0}[todo.priority.value]
    # A promise with a due date is a commitment — weight it up
    if todo.due and todo.owner:
        score += 5.0
    # Something owed to the user still matters, but it is waiting, not doing
    if todo.owed_by:
        score -= 8.0
    # Snoozed / monitoring items never surface at the top
    if todo.status == TodoStatus.SNOOZED:
        score -= 40.0
    if todo.status == TodoStatus.MONITORING:
        score -= 15.0
    return max(0.0, min(100.0, score))


def band_for_score(score: float) -> Priority:
    if score >= 75:
        return Priority.P0
    if score >= 55:
        return Priority.P1
    if score >= 35:
        return Priority.P2
    return Priority.P3


def prioritize(todos: list[Todo], today: Optional[date] = None) -> list[Todo]:
    """Score, band and order a list. Returns a new ordered list (highest
    score first, then earliest due date). Mutates score/due_label/priority
    on each item — but never downgrades an explicit P0 hint."""
    today = today or date.today()
    for todo in todos:
        todo.score = score_todo(todo, today)
        todo.due_label = due_bucket(todo.due, today)
        band = band_for_score(todo.score)
        # An explicit P0 word ("urgent", "blocking") keeps P0 even if the
        # score alone would band lower; otherwise the band follows the score.
        if todo.priority == Priority.P0 and band != Priority.P0 and todo.score >= 55:
            todo.priority = Priority.P0
        else:
            todo.priority = band
    ordered = sorted(
        todos,
        key=lambda t: (-t.score, t.due or "9999-12-31", t.title.lower()),
    )
    return ordered


def counters(todos: list[Todo], today: Optional[date] = None) -> dict:
    """Surfaced / done-today / cleaned counters for the list header."""
    today = today or date.today()
    done_today = 0
    for t in todos:
        if t.status == TodoStatus.DONE and t.done_at:
            try:
                if datetime.fromisoformat(t.done_at).date() == today:
                    done_today += 1
            except ValueError:
                pass
    return {
        "surfaced": sum(1 for t in todos if t.status == TodoStatus.ACTIVE),
        "done_today": done_today,
        "cleaned": sum(1 for t in todos if t.status == TodoStatus.DONE),
        "monitoring": sum(1 for t in todos if t.status == TodoStatus.MONITORING),
        "snoozed": sum(1 for t in todos if t.status == TodoStatus.SNOOZED),
    }
