"""Focus mode: hold non-urgent notifications until focus ends.

Bond's focus mode holds Slack messages and notifications and only
interrupts when something needs you. Keepword does the same, locally:
``start_focus(minutes)`` holds every non-urgent notification in the
store's queue; urgent items (P0 or overdue) still interrupt immediately
through ``notify.notify_focus_aware``; when focus ends — on time or
early — the held queue is delivered as one digest notification, so
nothing is lost.

State lives in the store (``focus_until`` + ``held_notifications``),
so focus survives a restart and the queue is never dropped silently.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from .notify import Notifier, _send_now, is_focus_active
from .store import Store


def start_focus(store: Store, minutes: int,
                now: Optional[datetime] = None) -> dict:
    """Start focus mode for `minutes` minutes. Returns the end time.

    Starting focus again while already focused extends it. Raises
    ValueError for a non-positive duration."""
    if minutes <= 0:
        raise ValueError("Focus needs a positive number of minutes.")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    until = now + timedelta(minutes=minutes)
    store.focus_until = until.isoformat()
    store.save()
    return {"ok": True, "until": store.focus_until, "minutes": minutes,
            "detail": f"Focus on until {until.strftime('%H:%M')} — "
                      f"non-urgent notifications will be held."}


def focus_status(store: Store, now: Optional[datetime] = None) -> dict:
    """Current focus state: active?, until, held count, minutes left."""
    now = now or datetime.now(timezone.utc)
    active = is_focus_active(store, now)
    minutes_left = None
    if active:
        until = datetime.fromisoformat(store.focus_until)
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        minutes_left = max(0.0, (until - now).total_seconds() / 60.0)
    return {"active": active, "until": store.focus_until,
            "held": len(store.held_notifications),
            "minutes_left": minutes_left}


def build_digest(store: Store) -> str:
    """One digest text for everything held during focus."""
    held = store.held_notifications
    if not held:
        return "Focus ended — nothing was held."
    lines = [f"Focus ended — {len(held)} held "
             f"notification{'s' if len(held) != 1 else ''}:"]
    for h in held:
        lines.append(f"  • {h.get('title', '')}"
                     + (f" — {h.get('body', '')}" if h.get("body") else ""))
    return "\n".join(lines)


def end_focus(store: Store, notifier: Optional[Notifier] = None,
              now: Optional[datetime] = None) -> dict:
    """End focus (early or on time) and deliver the held queue as one
    digest notification. Safe to call when focus is not active — it
    still flushes anything held. Returns how many were delivered."""
    held = list(store.held_notifications)
    was_active = is_focus_active(store, now)
    store.focus_until = ""
    store.held_notifications = []
    store.save()
    delivered = 0
    result = None
    if held:
        digest = build_digest_from(held)
        result = _send_now("Keepword — held while you were focused",
                           digest, notifier)
        delivered = len(held)
    return {"ok": True, "was_active": was_active,
            "delivered": delivered, "result": result,
            "detail": (f"Delivered {delivered} held notification(s) as a digest."
                       if delivered else "Focus ended — nothing was held.")}


def build_digest_from(held: list[dict]) -> str:
    """Digest text for an explicit list of held notifications."""
    if not held:
        return "Focus ended — nothing was held."
    lines = [f"{len(held)} held notification"
             f"{'s' if len(held) != 1 else ''} while you were focused:"]
    for h in held:
        lines.append(f"  • {h.get('title', '')}"
                     + (f" — {h.get('body', '')}" if h.get("body") else ""))
    return "\n".join(lines)


def check_focus_expiry(store: Store, notifier: Optional[Notifier] = None,
                       now: Optional[datetime] = None) -> dict:
    """If focus has expired (or was never ended) but items are held,
    deliver the digest now. A no-op otherwise. The routine runner
    calls this each tick so an expired focus never swallows notices."""
    now = now or datetime.now(timezone.utc)
    if store.focus_until and not is_focus_active(store, now):
        return end_focus(store, notifier=notifier, now=now)
    if store.held_notifications and not store.focus_until:
        return end_focus(store, notifier=notifier, now=now)
    return {"ok": True, "was_active": is_focus_active(store, now),
            "delivered": 0, "detail": "Focus still active or nothing held."}


# Re-export for callers that only import focus.
__all__ = ["start_focus", "end_focus", "focus_status", "build_digest",
           "build_digest_from", "check_focus_expiry", "is_focus_active"]
