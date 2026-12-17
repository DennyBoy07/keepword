"""Tests for the team / leader view (comparison row 30)."""
from __future__ import annotations

from datetime import date

from keepword.models import Priority, Todo, TodoStatus
from keepword.store import Store
from keepword.team import (discover_team, format_overview, member_summary,
                           team_overview, team_slipping)

TODAY = date(2026, 12, 16)


def _member_store(tmp_path, folder, todos):
    path = tmp_path / folder
    path.mkdir()
    store = Store(path / "store.json")
    store.merge_todos(todos, TODAY)
    store.save()
    return store


def _todo(title, priority=Priority.P2, status=TodoStatus.ACTIVE, due=""):
    return Todo(id=title.lower().replace(" ", "-"), title=title,
                priority=priority, status=status, due=due)


def test_discover_team_skips_empty_folders(tmp_path):
    (tmp_path / "empty").mkdir()
    _member_store(tmp_path, "ana-sharma",
                  [_todo("Send the report", Priority.P0)])
    members = discover_team(tmp_path)
    assert [name for name, _ in members] == ["Ana Sharma"]


def test_discover_team_empty_dir(tmp_path):
    assert discover_team(tmp_path) == []


def test_member_summary_counts(tmp_path):
    _member_store(tmp_path, "ana", [
        _todo("Critical fix", Priority.P0),
        _todo("Old invoice", Priority.P2, due="2026-12-10"),
        _todo("Done thing", Priority.P3, status=TodoStatus.DONE),
        _todo("Waiting on vendor", Priority.P2, status=TodoStatus.MONITORING),
    ])
    _, store = discover_team(tmp_path)[0]
    summary = member_summary("Ana", store, TODAY)
    assert summary["open"] == 3
    # "Old invoice" is overdue, so the store re-bands it to P0 on merge.
    assert summary["critical"] == 2
    assert summary["overdue"] == 1
    assert summary["monitoring"] == 1
    assert summary["done"] == 1


def test_team_overview_rolls_up_and_flags_slipping(tmp_path):
    _member_store(tmp_path, "ana", [
        _todo("Critical fix", Priority.P0),
        _todo("Old invoice", Priority.P2, due="2026-12-10"),
    ])
    _member_store(tmp_path, "ravi", [
        _todo("Review draft", Priority.P2),
    ])
    overview = team_overview(tmp_path, TODAY)
    # "Old invoice" is overdue, so the store re-bands it to P0 on merge.
    assert overview["totals"] == {"people": 2, "open": 3,
                                  "critical": 2, "overdue": 1}
    assert len(overview["members"]) == 2
    slipping = overview["slipping"]
    assert len(slipping) == 2
    assert slipping[0]["reason"] == "critical"  # critical sorts first
    assert slipping[0]["person"] == "Ana"
    assert {s["title"] for s in slipping} == {"Critical fix", "Old invoice"}


def test_team_overview_nothing_slipping(tmp_path):
    _member_store(tmp_path, "ana", [_todo("Review draft", Priority.P2)])
    overview = team_overview(tmp_path, TODAY)
    assert overview["slipping"] == []
    assert "Nothing slipping." in format_overview(overview)


def test_team_slipping_includes_quiet_threads(tmp_path):
    # A to-do owed by someone whose thread went quiet >7 days.
    todo = _todo("Chase the contract", Priority.P2)
    todo.owed_by = "Vendor"
    store = _member_store(tmp_path, "ana", [todo])
    # Fake an old interaction by backdating the to-do's timestamps.
    store.todos[todo.id].created_at = "2026-12-01T00:00:00+00:00"
    store.todos[todo.id].updated_at = "2026-12-01T00:00:00+00:00"
    store.save()
    slipping = team_slipping(tmp_path, days=7, today=TODAY)
    assert any(s["person"] == "Ana" and "Vendor" in s["title"]
               for s in slipping)


def test_format_overview_text(tmp_path):
    _member_store(tmp_path, "ana", [_todo("Critical fix", Priority.P0)])
    text = format_overview(team_overview(tmp_path, TODAY))
    assert "Team: 1 people, 1 open items (1 critical, 0 overdue)" in text
    assert "Ana: 1 open (1 critical" in text
    assert "Slipping across the team:" in text
    assert "Critical fix" in text
