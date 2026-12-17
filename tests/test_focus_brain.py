"""Tests for focus mode, undo + shown reasoning, and the company
brain. Offline, no credentials, no network."""
from __future__ import annotations

from datetime import date, datetime, timezone

from keepword.brain import (
    area_summary,
    person_profile,
    slipping_people,
    what_matters_now,
    who_matters,
)
from keepword.focus import (
    build_digest,
    check_focus_expiry,
    end_focus,
    focus_status,
    start_focus,
)
from keepword.models import CalendarEvent, Priority, Promise, Todo, TodoStatus
from keepword.notify import MockNotifier, notify_focus_aware, nudge_urgent
from keepword.store import Store

UTC = timezone.utc
TODAY = date(2026, 12, 16)


def _store(tmp_path, todos=(), promises=(), events=()):
    store = Store(tmp_path / "store.json")
    for t in todos:
        store.todos[t.id] = t
    for p in promises:
        store.promises[p.id] = p
    for e in events:
        store.events[e.id] = e
    return store


def _todo(tid, title, **kw):
    d = {"id": tid, "title": title}
    d.update(kw)
    return Todo(**d)


def _now(h=10, mi=0):
    return datetime(2026, 12, 16, h, mi, tzinfo=UTC)


# ------------------------------------------------------------------ focus
def test_focus_holds_non_urgent_and_delivers_digest(tmp_path):
    store = _store(tmp_path)
    notifier = MockNotifier()
    start_focus(store, 25, now=_now())
    assert focus_status(store, now=_now())["active"] is True
    r1 = notify_focus_aware(store, "Slack: Ana", "pricing draft ready",
                            notifier=notifier, now=_now())
    assert r1["held"] is True
    assert notifier.notifications == []  # nothing interrupted
    assert len(store.held_notifications) == 1
    out = end_focus(store, notifier=notifier, now=_now())
    assert out["delivered"] == 1
    assert len(notifier.notifications) == 1  # the digest
    assert "Ana" in notifier.notifications[0]["body"]
    assert focus_status(store, now=_now())["active"] is False
    assert store.held_notifications == []


def test_focus_urgent_still_interrupts(tmp_path):
    store = _store(tmp_path, todos=[
        _todo("t1", "Fix the outage now", priority=Priority.P0),
    ])
    notifier = MockNotifier()
    start_focus(store, 25, now=_now())
    results = nudge_urgent(store, today=TODAY, notifier=notifier)
    assert len(results) == 1
    assert results[0].get("held") is False
    assert len(notifier.notifications) == 1
    assert "outage" in notifier.notifications[0]["title"]


def test_focus_expires_and_digest_flushed_by_check(tmp_path):
    store = _store(tmp_path)
    notifier = MockNotifier()
    start_focus(store, 25, now=_now(10, 0))
    notify_focus_aware(store, "Note", "held one", notifier=notifier,
                       now=_now(10, 5))
    # 10:30 — focus has expired; the expiry check flushes the digest.
    out = check_focus_expiry(store, notifier=notifier, now=_now(10, 30))
    assert out["delivered"] == 1
    assert len(notifier.notifications) == 1
    assert focus_status(store, now=_now(10, 30))["active"] is False


def test_focus_no_notifications_end_is_quiet(tmp_path):
    store = _store(tmp_path)
    notifier = MockNotifier()
    start_focus(store, 25, now=_now())
    out = end_focus(store, notifier=notifier, now=_now())
    assert out["delivered"] == 0
    assert notifier.notifications == []


def test_focus_state_survives_reload(tmp_path):
    store = _store(tmp_path)
    start_focus(store, 25, now=_now())
    notify_focus_aware(store, "Held", "one", notifier=MockNotifier(),
                       now=_now())
    reloaded = Store(tmp_path / "store.json")
    assert focus_status(reloaded, now=_now())["active"] is True
    assert len(reloaded.held_notifications) == 1


def test_start_focus_rejects_non_positive(tmp_path):
    import pytest
    store = _store(tmp_path)
    with pytest.raises(ValueError):
        start_focus(store, 0)


def test_build_digest_text(tmp_path):
    store = _store(tmp_path)
    store.held_notifications = [
        {"title": "A", "body": "first"},
        {"title": "B", "body": "second"},
    ]
    digest = build_digest(store)
    assert "2 held" in digest
    assert "A — first" in digest
    assert "B — second" in digest


# ------------------------------------------------------------------ undo
def test_undo_complete_restores_active(tmp_path):
    store = _store(tmp_path, todos=[_todo("t1", "Send the report")])
    assert store.complete_todo("t1", reason="Sent it") is True
    assert store.get_todo("t1").status == TodoStatus.DONE
    out = store.undo()
    assert out["ok"] is True and out["op"] == "complete"
    assert store.get_todo("t1").status == TodoStatus.ACTIVE
    assert store.get_todo("t1").done_at == ""


def test_undo_snooze_restores_status_and_date(tmp_path):
    store = _store(tmp_path, todos=[_todo("t1", "Send the report")])
    store.snooze_todo("t1", "2026-12-20")
    assert store.get_todo("t1").status == TodoStatus.SNOOZED
    out = store.undo()
    assert out["ok"] is True and out["op"] == "snooze"
    assert store.get_todo("t1").status == TodoStatus.ACTIVE
    assert store.get_todo("t1").snoozed_until == ""


def test_undo_delegate_and_priority(tmp_path):
    store = _store(tmp_path, todos=[_todo("t1", "Send the report")])
    store.delegate_todo("t1", "Ana Sharma")
    assert store.get_todo("t1").status == TodoStatus.MONITORING
    assert store.undo()["op"] == "delegate"
    assert store.get_todo("t1").status == TodoStatus.ACTIVE
    assert store.get_todo("t1").owed_by == ""
    store.set_priority("t1", Priority.P0)
    assert store.get_todo("t1").priority == Priority.P0
    assert store.undo()["op"] == "priority"
    assert store.get_todo("t1").priority == Priority.P2


def test_undo_delete_restores_whole_item(tmp_path):
    store = _store(tmp_path, todos=[
        _todo("t1", "Send the report", area="Ops", due="2026-12-18")])
    assert store.delete_todo("t1") is True
    assert store.get_todo("t1") is None
    out = store.undo()
    assert out["ok"] is True and out["op"] == "delete"
    restored = store.get_todo("t1")
    assert restored is not None
    assert restored.title == "Send the report"
    assert restored.area == "Ops" and restored.due == "2026-12-18"


def test_undo_empty_stack(tmp_path):
    store = _store(tmp_path)
    out = store.undo()
    assert out["ok"] is False
    assert "Nothing to undo" in out["detail"]


def test_undo_is_lifo_and_capped(tmp_path):
    store = _store(tmp_path, todos=[
        _todo("t1", "One"), _todo("t2", "Two"), _todo("t3", "Three")])
    store.complete_todo("t1")
    store.complete_todo("t2")
    store.complete_todo("t3")
    assert store.undo()["todo_id"] == "t3"  # newest first
    assert store.undo()["todo_id"] == "t2"
    assert store.undo()["todo_id"] == "t1"
    assert store.undo()["ok"] is False


def test_undo_unfulfils_promises_it_fulfilled(tmp_path):
    store = _store(tmp_path,
                   todos=[_todo("t1", "Send the report")],
                   promises=[Promise(id="p1", text="Send the report",
                                     promisor="", todo_id="t1")])
    store.complete_todo("t1")
    assert store.promises["p1"].fulfilled is True
    store.undo()
    assert store.promises["p1"].fulfilled is False


def test_undo_stack_persists_across_reload(tmp_path):
    store = _store(tmp_path, todos=[_todo("t1", "Send the report")])
    store.complete_todo("t1")
    reloaded = Store(tmp_path / "store.json")
    out = reloaded.undo()
    assert out["ok"] is True
    assert reloaded.get_todo("t1").status == TodoStatus.ACTIVE


def test_done_reason_recorded_and_shown(tmp_path):
    store = _store(tmp_path, todos=[
        _todo("t1", "Send the report"),
        _todo("t2", "Share the deck"),
    ])
    store.complete_todo("t1", reason="Completion evidence found in Slack #general — Ana")
    store.complete_todo("t2", reason="Marked done")
    reasons = store.done_items_with_reasons()
    assert len(reasons) == 2
    by_id = {r["id"]: r for r in reasons}
    assert by_id["t1"]["done_reason"] == (
        "Completion evidence found in Slack #general — Ana")
    # The reason is also on the history entry, so the CLI can show it.
    done_entries = [h for h in store.history if h["event"] == "done"]
    assert done_entries[0].get("reason", "").startswith("Completion evidence")


def test_auto_checkoff_records_evidence_reason(tmp_path):
    store = _store(tmp_path, todos=[
        _todo("t1", "Send the quarterly report"),
    ])
    done = store.check_completion_evidence(
        ["I sent the quarterly report to the board"])
    assert done == ["t1"]
    assert store.get_todo("t1").done_reason.startswith("Completion evidence:")


# ------------------------------------------------------------------ brain
def _brain_store(tmp_path):
    return _store(
        tmp_path,
        todos=[
            _todo("t1", "Send Ana the pricing proposal",
                  owner="", owed_to="Ana Sharma", area="Sales",
                  created_at="2026-12-10T09:00:00+00:00",
                  updated_at="2026-12-15T09:00:00+00:00"),
            _todo("t2", "Review Karthik's launch checklist",
                  owner="Karthik", area="Ops",
                  created_at="2026-12-14T09:00:00+00:00",
                  updated_at="2026-12-14T09:00:00+00:00"),
            _todo("t3", "Send Ana the contract", owed_to="Ana Sharma",
                  area="Sales", status=TodoStatus.DONE,
                  created_at="2026-12-08T09:00:00+00:00",
                  updated_at="2026-12-08T09:00:00+00:00",
                  done_at="2026-12-08T10:00:00+00:00"),
        ],
        promises=[
            Promise(id="p1", text="Send the pricing proposal by Friday",
                    promisor="", promisee="Ana Sharma", due="2026-12-18",
                    created_at="2026-12-10T09:00:00+00:00"),
            Promise(id="p2", text="Share the launch numbers",
                    promisor="Karthik", promisee="",
                    created_at="2026-12-14T09:00:00+00:00"),
        ],
        events=[
            CalendarEvent(id="e1", title="Weekly sync with Ana",
                          start="2026-12-17T10:00:00",
                          attendees=["Ana Sharma"]),
            CalendarEvent(id="e2", title="Launch planning",
                          start="2026-12-12T14:00:00",
                          attendees=["Karthik"]),
        ],
    )


def test_person_profile_both_ways(tmp_path):
    store = _brain_store(tmp_path)
    prof = person_profile(store, "Ana Sharma")
    assert prof["name"] == "Ana Sharma"
    assert prof["interactions"] >= 4  # todos + promise + event
    assert any(p["text"].startswith("Send the pricing proposal")
               for p in prof["promises_made"])  # you promised her
    assert prof["promises_owed"] == []  # she promised nothing
    assert "Sales" in prof["areas"]
    assert prof["last_seen"] == "2026-12-17"  # the upcoming meeting

    karthik = person_profile(store, "Karthik")
    assert any(p["text"] == "Share the launch numbers"
               for p in karthik["promises_owed"])  # he promised you


def test_person_profile_partial_name_matches(tmp_path):
    store = _brain_store(tmp_path)
    assert person_profile(store, "Ana")["name"] == "Ana Sharma"
    assert person_profile(store, "Nobody")["interactions"] == 0


def test_who_matters_ranks_by_frequency(tmp_path):
    store = _brain_store(tmp_path)
    ranked = who_matters(store, limit=5)
    assert ranked[0]["name"] == "Ana Sharma"
    assert ranked[0]["interactions"] > ranked[1]["interactions"]


def test_slipping_people_quiet_threads(tmp_path):
    store = _brain_store(tmp_path)
    # Karthik last heard from 2026-12-14; on 2026-12-16 that is 2 days.
    assert slipping_people(store, days=7, today=TODAY) == []
    slipping = slipping_people(store, days=1, today=TODAY)
    names = [s["name"] for s in slipping]
    assert "Karthik" in names
    assert "Ana Sharma" not in names  # meeting tomorrow keeps her fresh
    karthik = [s for s in slipping if s["name"] == "Karthik"][0]
    assert karthik["open_todos"] >= 1
    assert karthik["open_promises"] >= 1


def test_area_summary(tmp_path):
    store = _brain_store(tmp_path)
    summary = area_summary(store)
    assert summary["Sales"]["open"] == 1  # t1 open; t3 done
    assert summary["Sales"]["done"] == 1
    assert "Ana Sharma" in summary["Sales"]["people"]
    assert summary["Ops"]["open"] == 1


def test_what_matters_now(tmp_path):
    store = _brain_store(tmp_path)
    snap = what_matters_now(store, today=TODAY)
    assert snap["top_people"][0]["name"] == "Ana Sharma"
    assert snap["open_promises"] == 2
    assert snap["p0_open"] == 0
    assert "Sales" in snap["summary"]
    assert "Sales" in [a["area"] for a in snap["top_areas"]]


def test_brain_needs_no_network_or_keys(tmp_path):
    """The brain is pure local computation over the store."""
    store = _brain_store(tmp_path)
    snap = what_matters_now(store, today=TODAY)
    assert isinstance(snap["summary"], str) and snap["summary"]
