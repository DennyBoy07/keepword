"""Tests for routines: schedules, plain-language parsing, the runner,
and the daemon loop. Offline, no credentials, no network."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from keepword.models import CalendarEvent, Priority, Promise, Todo, TodoStatus
from keepword.routines import (
    add_routine,
    default_routines,
    disable_routine,
    enable_routine,
    list_routines,
    load_state,
    parse_routine,
    run_due_routines,
    run_routines_forever,
)
from keepword.store import Store

UTC = timezone.utc


def dt(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=UTC)


# 2026-12-16 is a Wednesday.
WED_0800 = dt(2026, 12, 16, 8, 0)
WED_0900 = dt(2026, 12, 16, 9, 0)
WED_1800 = dt(2026, 12, 16, 18, 0)
MON_0800 = dt(2026, 12, 21, 8, 0)
SAT_0900 = dt(2026, 12, 19, 9, 0)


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


# ------------------------------------------------------------------ defaults
def test_default_routines_cover_all_builtins(tmp_path):
    routines = default_routines()
    actions = {r["action"] for r in routines}
    for action in ("morning_brief", "meeting_prep", "followup_check",
                   "evening_summary", "weekly_priorities", "balls_dropping",
                   "goal_chaser", "people_slipping",
                   "post_meeting_debrief", "what_you_said"):
        assert action in actions
    assert all(r["enabled"] for r in routines)
    assert len({r["id"] for r in routines}) == len(routines)


def test_load_state_seeds_defaults_and_persists(tmp_path):
    path = tmp_path / "routines.json"
    state = load_state(path)
    assert len(state["routines"]) == len(default_routines())
    assert path.exists()
    # Second load reads the file, not fresh defaults.
    state["routines"][0]["enabled"] = False
    from keepword.routines import save_state
    save_state(state, path)
    assert load_state(path)["routines"][0]["enabled"] is False


# ------------------------------------------------------------------ parsing
def test_parse_weekday_brief():
    r = parse_routine("every weekday at 9am brief me")
    assert r["action"] == "morning_brief"
    assert r["schedule"] == {"kind": "daily", "time": "09:00", "days": "weekdays"}


def test_parse_monday_priorities():
    r = parse_routine("every monday at 8am weekly priorities")
    assert r["action"] == "weekly_priorities"
    assert r["schedule"] == {"kind": "weekly", "weekday": 0, "time": "08:00"}


def test_parse_hourly_followup():
    r = parse_routine("every hour check follow-ups")
    assert r["action"] == "followup_check"
    assert r["schedule"] == {"kind": "interval", "minutes": 60}


def test_parse_before_meeting_prep():
    r = parse_routine("30 minutes before meetings prep me")
    assert r["action"] == "meeting_prep"
    assert r["schedule"] == {"kind": "before_event", "minutes_before": 30}


def test_parse_evening_shutdown_pm():
    r = parse_routine("every day at 6pm evening shutdown")
    assert r["action"] == "evening_summary"
    assert r["schedule"]["time"] == "18:00"


def test_parse_every_two_hours():
    r = parse_routine("every 2 hours check follow-ups")
    assert r["schedule"] == {"kind": "interval", "minutes": 120}


def test_parse_gibberish_raises():
    with pytest.raises(ValueError):
        parse_routine("do the thing sometime")


def test_parse_empty_raises():
    with pytest.raises(ValueError):
        parse_routine("   ")


# ------------------------------------------------------------------ enable/disable/add
def test_enable_disable_roundtrip(tmp_path):
    path = tmp_path / "routines.json"
    assert disable_routine(path, "daily-briefing") is True
    assert [r for r in list_routines(path)
            if r["id"] == "daily-briefing"][0]["enabled"] is False
    assert enable_routine(path, "daily-briefing") is True
    assert [r for r in list_routines(path)
            if r["id"] == "daily-briefing"][0]["enabled"] is True
    assert disable_routine(path, "no-such-routine") is False


def test_add_custom_routine(tmp_path):
    path = tmp_path / "routines.json"
    r = add_routine(path, "every weekday at 9am brief me")
    assert r["id"].startswith("custom-")
    assert any(x["id"] == r["id"] for x in list_routines(path))


# ------------------------------------------------------------------ due logic
def test_daily_brief_runs_once_at_0800_weekday(tmp_path):
    path = tmp_path / "routines.json"
    store = _store(tmp_path, todos=[_todo("t1", "Send the report")])
    results = run_due_routines(store, now=WED_0800, routines_path=path)
    names = [r["name"] for r in results]
    assert "Daily Briefing" in names
    # Second run at the same minute: not due again.
    assert run_due_routines(store, now=WED_0800, routines_path=path) == []
    # 09:00: Balls Dropping + People Slipping become due (brief not due).
    later = run_due_routines(store, now=WED_0900, routines_path=path)
    assert "Daily Briefing" not in [r["name"] for r in later]
    assert "Balls Dropping" in [r["name"] for r in later]


def test_weekday_routines_skip_saturday(tmp_path):
    path = tmp_path / "routines.json"
    store = _store(tmp_path)
    results = run_due_routines(store, now=SAT_0900, routines_path=path)
    assert "Daily Briefing" not in [r["name"] for r in results]
    assert "Balls Dropping" not in [r["name"] for r in results]
    # People Slipping runs daily, including Saturday.
    assert "People Slipping" in [r["name"] for r in results]


def test_weekly_routine_only_on_monday(tmp_path):
    path = tmp_path / "routines.json"
    store = _store(tmp_path)
    wed = run_due_routines(store, now=WED_0800, routines_path=path)
    assert "Weekly Priorities & Goals" not in [r["name"] for r in wed]
    mon = run_due_routines(store, now=MON_0800, routines_path=path)
    assert "Weekly Priorities & Goals" in [r["name"] for r in mon]
    assert "Goal Chaser" not in [r["name"] for r in mon]  # 08:30, not yet
    mon_later = run_due_routines(store, now=dt(2026, 12, 21, 8, 30),
                                 routines_path=path)
    assert "Goal Chaser" in [r["name"] for r in mon_later]


def test_interval_followup_checker_runs_hourly(tmp_path):
    path = tmp_path / "routines.json"
    store = _store(tmp_path)
    first = run_due_routines(store, now=WED_0800, routines_path=path)
    assert "24h Follow-up Checker" in [r["name"] for r in first]
    # 30 min later: not due.
    half = run_due_routines(store, now=dt(2026, 12, 16, 8, 30),
                            routines_path=path)
    assert "24h Follow-up Checker" not in [r["name"] for r in half]
    # 61 min later: due again.
    later = run_due_routines(store, now=dt(2026, 12, 16, 9, 1),
                             routines_path=path)
    assert "24h Follow-up Checker" in [r["name"] for r in later]


def test_disabled_routine_never_runs(tmp_path):
    path = tmp_path / "routines.json"
    disable_routine(path, "daily-briefing")
    store = _store(tmp_path)
    results = run_due_routines(store, now=WED_0800, routines_path=path)
    assert "Daily Briefing" not in [r["name"] for r in results]


def test_followup_checker_finds_overdue_and_stale(tmp_path):
    path = tmp_path / "routines.json"
    store = _store(
        tmp_path,
        todos=[
            _todo("t1", "Send the pricing proposal", due="2026-12-15",
                  priority=Priority.P1),
            _todo("t2", "Wait on Ana for the contract",
                  status=TodoStatus.MONITORING, owed_by="Ana Sharma",
                  updated_at="2026-12-14T08:00:00+00:00"),
        ],
        promises=[Promise(id="p1", text="Send the deck by Friday",
                          promisor="Ana Sharma", due="2026-12-15")],
    )
    results = run_due_routines(store, now=WED_0800, routines_path=path)
    checker = [r for r in results if r["name"] == "24h Follow-up Checker"][0]
    assert checker["ok"] is True
    assert "Send the pricing proposal" in checker["result"]
    assert "Send the deck" in checker["result"]
    assert "Ana Sharma" in checker["result"]


def test_followup_checker_quiet_when_nothing_slipping(tmp_path):
    path = tmp_path / "routines.json"
    store = _store(tmp_path, todos=[_todo("t1", "Send the report")])
    results = run_due_routines(store, now=WED_0800, routines_path=path)
    checker = [r for r in results if r["name"] == "24h Follow-up Checker"][0]
    assert "Nothing overdue" in checker["result"]


def test_balls_dropping_surfaces_p0_and_overdue(tmp_path):
    path = tmp_path / "routines.json"
    store = _store(tmp_path, todos=[
        _todo("t1", "Fix the outage now", priority=Priority.P0),
        _todo("t2", "Send the late invoice", due="2026-12-15"),
    ])
    results = run_due_routines(store, now=WED_0900, routines_path=path)
    balls = [r for r in results if r["name"] == "Balls Dropping"][0]
    assert "Fix the outage" in balls["result"]
    assert "Send the late invoice" in balls["result"]


def test_what_you_said_lists_your_open_promises(tmp_path):
    path = tmp_path / "routines.json"
    store = _store(tmp_path, promises=[
        Promise(id="p1", text="Send the pricing proposal by Friday",
                promisor="", promisee="Ana Sharma", due="2026-12-18"),
    ])
    results = run_due_routines(store, now=dt(2026, 12, 16, 17, 0),
                               routines_path=path)
    mine = [r for r in results if r["name"] == "What you said you'd do"][0]
    assert "Send the pricing proposal" in mine["result"]


def test_meeting_prep_runs_before_event_once(tmp_path):
    path = tmp_path / "routines.json"
    store = _store(tmp_path, events=[
        CalendarEvent(id="e1", title="Weekly sync with Ana",
                      start="2026-12-16T10:00:00",
                      end="2026-12-16T10:30:00",
                      attendees=["Ana Sharma"]),
    ], promises=[
        Promise(id="p1", text="Send the pricing proposal",
                promisor="", promisee="Ana Sharma"),
    ])
    # 09:45 — 15 min before the 10:00 meeting: prep is due.
    results = run_due_routines(store, now=dt(2026, 12, 16, 9, 45),
                               routines_path=path)
    prep = [r for r in results if r["name"] == "Meeting Prep"]
    assert len(prep) == 1
    assert "Ana Sharma" in prep[0]["result"]
    assert "pricing proposal" in prep[0]["result"]
    # Second tick: already prepped, no repeat.
    again = run_due_routines(store, now=dt(2026, 12, 16, 9, 50),
                             routines_path=path)
    assert [r for r in again if r["name"] == "Meeting Prep"] == []


def test_post_meeting_debrief_after_event(tmp_path):
    path = tmp_path / "routines.json"
    store = _store(tmp_path, events=[
        CalendarEvent(id="e1", title="Weekly sync with Ana",
                      start="2026-12-16T09:00:00",
                      end="2026-12-16T09:30:00",
                      attendees=["Ana Sharma"]),
    ], todos=[
        _todo("t1", "Send Ana the pricing proposal", owed_to="Ana Sharma"),
    ])
    results = run_due_routines(store, now=dt(2026, 12, 16, 9, 45),
                               routines_path=path)
    debrief = [r for r in results if r["name"] == "Post-meeting debrief"]
    assert len(debrief) == 1
    assert "Weekly sync with Ana" in debrief[0]["result"]
    assert "pricing proposal" in debrief[0]["result"]
    # Not run twice for the same event.
    again = run_due_routines(store, now=dt(2026, 12, 16, 9, 50),
                             routines_path=path)
    assert [r for r in again if r["name"] == "Post-meeting debrief"] == []


def test_routine_results_are_text_not_sends(tmp_path):
    """Routines return text; they never send anything themselves."""
    path = tmp_path / "routines.json"
    store = _store(tmp_path)
    results = run_due_routines(store, now=WED_0800, routines_path=path)
    assert results  # something ran
    for r in results:
        assert isinstance(r["result"], str)
        assert r["ok"] is True
        assert "error" in r and r["error"] == ""


def test_daemon_loop_ticks_and_stops(tmp_path):
    path = tmp_path / "routines.json"
    store = _store(tmp_path)
    out = run_routines_forever(store, routines_path=path,
                               poll_seconds=0.05, stop_after=0.12)
    assert out["ticks"] >= 2
    assert out["results"] >= 1  # e.g. the hourly follow-up checker


def test_unknown_action_reported_not_raised(tmp_path):
    from keepword.routines import _run_one
    store = _store(tmp_path)
    bad = {"id": "bad", "name": "Bad", "action": "teleport",
           "schedule": {"kind": "interval", "minutes": 60},
           "enabled": True, "last_run": ""}
    result = _run_one(store, bad, WED_0800)
    assert result["ok"] is False
    assert "teleport" in result["error"]
