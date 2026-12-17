"""Urgent nudge: real OS notification popups, behind a pluggable interface.

Bond pops an urgent nudge when something urgent arrives. Keepword does
the same: ``find_urgent`` picks the urgent items (P0 or overdue, active
only) and ``nudge_urgent`` fires one OS notification per item through
the configured notifier. Non-urgent items never fire.

Notifiers:
- ``MockNotifier``: records notifications in memory. Used by the demo,
  the tests, and CI — no desktop needed.
- ``ConsoleNotifier``: prints the nudge to stdout. The graceful fallback
  when no OS notifier is available (e.g. a headless server, or a
  missing ``notify-send``).
- ``WindowsToastNotifier``: a real Windows 10/11 toast via PowerShell +
  WinRT (no extra packages, no install). Falls back gracefully when
  PowerShell or the toast API is unavailable.
- ``MacNotifier``: macOS Notification Center via ``osascript``.
- ``LinuxNotifier``: ``notify-send`` (libnotify), when installed.

``get_notifier("auto")`` (default) picks the platform notifier, falling
back to the console when the platform one is not available. Real
notifiers never raise from ``notify()`` — a failure is reported as
``{"ok": False, ...}`` so the caller can fall back to console output.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timezone
from typing import Optional

from .models import Priority, Todo, TodoStatus
from .store import Store


def find_urgent(store: Store, today: Optional[date] = None) -> list[Todo]:
    """Urgent items only: active to-dos that are P0 or overdue.

    A P1–P3 item due in the future is not urgent and must not nudge."""
    today = today or date.today()
    urgent = []
    for todo in store.list_todos("active", today):
        if todo.status != TodoStatus.ACTIVE:
            continue
        if todo.priority == Priority.P0 or todo.is_overdue(today):
            urgent.append(todo)
    return urgent


class Notifier:
    """Interface every notifier implements."""

    name = "base"

    def notify(self, title: str, body: str) -> dict:
        raise NotImplementedError

    def available(self) -> bool:
        return True


class MockNotifier(Notifier):
    """Records notifications in memory. No desktop, no side effects."""

    name = "mock"

    def __init__(self):
        self.notifications: list[dict] = []

    def notify(self, title: str, body: str) -> dict:
        self.notifications.append({"title": title, "body": body})
        return {"ok": True, "notifier": "mock", "title": title,
                "detail": "recorded (mock notifier — no popup shown)"}


class ConsoleNotifier(Notifier):
    """Prints the nudge. Always available — the fallback of last resort."""

    name = "console"

    def notify(self, title: str, body: str) -> dict:
        print(f"🔔 {title}\n   {body}")
        return {"ok": True, "notifier": "console", "title": title,
                "detail": "printed to console (no OS notifier available)"}


class WindowsToastNotifier(Notifier):
    """Windows 10/11 toast notification via PowerShell + WinRT.

    No extra packages: PowerShell ships with Windows, and the WinRT
    toast API is built into Windows 10+. If PowerShell is missing or
    the toast call fails, notify() reports ok=False instead of raising."""

    name = "windows-toast"

    def available(self) -> bool:
        return sys.platform == "win32" and shutil.which("powershell") is not None

    def notify(self, title: str, body: str) -> dict:
        if not self.available():
            return {"ok": False, "notifier": self.name, "title": title,
                    "detail": "PowerShell not available on this machine"}
        # Escape for a PowerShell single-quoted string.
        ps_title = title.replace("'", "''")
        ps_body = body.replace("'", "''")
        script = (
            "[Windows.UI.Notifications.ToastNotificationManager, "
            "Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
            "$template = [Windows.UI.Notifications.ToastNotificationManager]::"
            "GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
            "$text = $template.GetElementsByTagName('text'); "
            f"$text.Item(0).AppendChild($template.CreateTextNode('{ps_title}')) | Out-Null; "
            f"$text.Item(1).AppendChild($template.CreateTextNode('{ps_body}')) | Out-Null; "
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($template); "
            "$notifier = [Windows.UI.Notifications.ToastNotificationManager]::"
            "CreateToastNotifier('Keepword'); "
            "$notifier.Show($toast)"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive",
                 "-Command", script],
                capture_output=True, text=True, timeout=30)
        except Exception as exc:  # noqa: BLE001 — report, never raise
            return {"ok": False, "notifier": self.name, "title": title,
                    "detail": f"toast failed: {exc}"}
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "unknown error").strip()
            return {"ok": False, "notifier": self.name, "title": title,
                    "detail": f"toast failed: {detail[:200]}"}
        return {"ok": True, "notifier": self.name, "title": title,
                "detail": "Windows toast shown"}


class MacNotifier(Notifier):
    """macOS Notification Center via osascript (ships with macOS)."""

    name = "mac-notification"

    def available(self) -> bool:
        return sys.platform == "darwin" and shutil.which("osascript") is not None

    def notify(self, title: str, body: str) -> dict:
        if not self.available():
            return {"ok": False, "notifier": self.name, "title": title,
                    "detail": "osascript not available on this machine"}
        script = (f'display notification "{_applescript_escape(body)}" '
                  f'with title "{_applescript_escape(title)}"')
        try:
            proc = subprocess.run(["osascript", "-e", script],
                                  capture_output=True, text=True, timeout=30)
        except Exception as exc:  # noqa: BLE001 — report, never raise
            return {"ok": False, "notifier": self.name, "title": title,
                    "detail": f"notification failed: {exc}"}
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "unknown error").strip()
            return {"ok": False, "notifier": self.name, "title": title,
                    "detail": f"notification failed: {detail[:200]}"}
        return {"ok": True, "notifier": self.name, "title": title,
                "detail": "macOS notification shown"}


def _applescript_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


class LinuxNotifier(Notifier):
    """Linux desktop notification via notify-send (libnotify)."""

    name = "linux-notify-send"

    def available(self) -> bool:
        return shutil.which("notify-send") is not None

    def notify(self, title: str, body: str) -> dict:
        if not self.available():
            return {"ok": False, "notifier": self.name, "title": title,
                    "detail": "notify-send not installed on this machine"}
        try:
            proc = subprocess.run(
                ["notify-send", "--app-name=Keepword", title, body],
                capture_output=True, text=True, timeout=30)
        except Exception as exc:  # noqa: BLE001 — report, never raise
            return {"ok": False, "notifier": self.name, "title": title,
                    "detail": f"notification failed: {exc}"}
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "unknown error").strip()
            return {"ok": False, "notifier": self.name, "title": title,
                    "detail": f"notification failed: {detail[:200]}"}
        return {"ok": True, "notifier": self.name, "title": title,
                "detail": "Linux notification shown"}


def get_notifier(name: Optional[str] = None) -> Notifier:
    """'mock' (records only), 'console' (prints), or 'auto' (default):
    the platform notifier when available, else the console fallback.

    The name can also come from the KEEPWORD_NOTIFIER env var."""
    name = (name or os.environ.get("KEEPWORD_NOTIFIER", "auto")).lower()
    if name == "mock":
        return MockNotifier()
    if name == "console":
        return ConsoleNotifier()
    if name == "auto":
        if sys.platform == "win32":
            candidate: Notifier = WindowsToastNotifier()
        elif sys.platform == "darwin":
            candidate = MacNotifier()
        else:
            candidate = LinuxNotifier()
        return candidate if candidate.available() else ConsoleNotifier()
    raise ValueError(f"Unknown notifier {name!r}: use 'mock', 'console' or 'auto'.")


def nudge_urgent(store: Store, today: Optional[date] = None,
                 notifier: Optional[Notifier] = None) -> list[dict]:
    """Fire one notification per urgent item; return the results.

    Non-urgent items are never notified. Urgent items interrupt even
    during focus mode (see focus.py) — they are never held. When the
    notifier reports a failure, the nudge is printed to the console as
    a fallback so an urgent item is never silently swallowed."""
    notifier = notifier or get_notifier()
    results: list[dict] = []
    for todo in find_urgent(store, today):
        title = f"Urgent: {todo.title}"
        body = f"[{todo.priority.value}] due {todo.due or '—'} — {todo.source_ref}"
        result = notify_focus_aware(store, title, body, urgent=True,
                                    notifier=notifier)
        results.append(result)
    return results


# ------------------------------------------------------------ focus-aware
def is_focus_active(store: Store, now: Optional[datetime] = None) -> bool:
    """True while focus mode is on. `now` is injectable for tests."""
    from datetime import datetime as _dt
    if not store.focus_until:
        return False
    try:
        until = _dt.fromisoformat(store.focus_until)
    except ValueError:
        return False
    now = now or _dt.now(timezone.utc)
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now < until


def _send_now(title: str, body: str,
              notifier: Optional[Notifier]) -> dict:
    """Send one notification immediately, console fallback on failure."""
    notifier = notifier or get_notifier()
    result = notifier.notify(title, body)
    if not result.get("ok"):
        ConsoleNotifier().notify(title, body + f" ({result.get('detail', '')})")
        result = dict(result, fallback="console")
    return result


def notify_focus_aware(store: Store, title: str, body: str,
                       urgent: bool = False,
                       notifier: Optional[Notifier] = None,
                       now: Optional[datetime] = None) -> dict:
    """The single choke point for outgoing notifications.

    - Urgent (P0 / overdue) always interrupts immediately, even in
      focus mode.
    - Non-urgent during focus mode is held in the store's queue and
      delivered as a digest when focus ends (see focus.py) — nothing
      is lost, nothing interrupts.
    - Otherwise it is sent immediately.
    Returns the notifier result, with ``held: True`` when queued."""
    from datetime import datetime as _dt
    if not urgent and is_focus_active(store, now):
        store.held_notifications.append({
            "title": title, "body": body, "at": _dt.now(timezone.utc).isoformat(),
            "urgent": False,
        })
        store.held_notifications = store.held_notifications[-100:]
        store.save()
        return {"ok": True, "held": True, "title": title,
                "detail": "held until focus ends"}
    result = _send_now(title, body, notifier)
    result["held"] = False
    return result


def notify(store: Store, title: str, body: str, urgent: bool = False,
           notifier: Optional[Notifier] = None,
           now: Optional[datetime] = None) -> dict:
    """Focus-aware notify (see notify_focus_aware)."""
    return notify_focus_aware(store, title, body, urgent=urgent,
                              notifier=notifier, now=now)
