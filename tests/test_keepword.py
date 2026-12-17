"""Tests for Keepword v1. Offline, no credentials, no network."""
from __future__ import annotations

import json
from datetime import date

import pytest

from keepword import __version__
from keepword.brief import evening_summary, meeting_prep, morning_brief
from keepword.approval import ApprovalGate, draft_delegation, draft_follow_up
from keepword.extract import (
    clean_task,
    detect_area,
    detect_priority_hint,
    extract_from_item,
    parse_due,
    split_trailing_due,
)
from keepword.ingest import import_notes_file, load_samples
from keepword.mcp_server import MCPServer
from keepword.models import Priority, SourceItem, SourceKind, Todo, TodoStatus
from keepword.prioritize import band_for_score, due_bucket, prioritize, score_todo
from keepword.providers import ApiKeyProvider, MockProvider, get_provider
from keepword.store import Store

TODAY = date(2026, 12, 16)  # Wednesday — matches the demo's fixed date


# ---------------------------------------------------------------- due dates
def test_parse_due_weekdays():
    assert parse_due("today", TODAY) == "2026-12-16"
    assert parse_due("tomorrow", TODAY) == "2026-12-17"
    assert parse_due("friday", TODAY) == "2026-12-18"
    assert parse_due("monday", TODAY) == "2026-12-21"
    assert parse_due("next week", TODAY) == "2026-12-23"
    assert parse_due("this week", TODAY) == "2026-12-18"
    assert parse_due("eod", TODAY) == "2026-12-16"
    assert parse_due("nonsense", TODAY) == ""
    assert parse_due("", TODAY) == ""


def test_split_trailing_due():
    assert split_trailing_due("send the report by Friday", TODAY) == (
        "send the report", "2026-12-18")
    assert split_trailing_due("check the login flow today", TODAY) == (
        "check the login flow", "2026-12-16")
    assert split_trailing_due("book the venue for next week", TODAY) == (
        "book the venue", "2026-12-23")
    assert split_trailing_due("review the contract draft", TODAY) == (
        "review the contract draft", "")


def test_clean_task_rejects_junk():
    title, due = clean_task("send the report by Friday", TODAY)
    assert title == "Send the report" and due == "2026-12-18"
    # single word / pronoun-start tasks are junk, not to-dos
    assert clean_task("send", TODAY) == ("", "")
    assert clean_task("them for the deck", TODAY) == ("", "")
    assert clean_task("review the new contract draft when you get a chance", TODAY)[0] == \
        "Review the new contract draft"


# ---------------------------------------------------------------- extraction
def _item(body, sender="Ana", kind=SourceKind.EMAIL, subject=""):
    return SourceItem(kind=kind, source_id="t1", sender=sender,
                      subject=subject, body=body, thread="test")


def test_extract_request_with_due():
    todos, promises = extract_from_item(
        _item("Can you please send me the Q4 sales numbers by Friday?"), TODAY)
    assert len(todos) == 1
    assert todos[0].title == "Send me the Q4 sales numbers"
    assert todos[0].due == "2026-12-18"
    assert todos[0].owed_to == "Ana"
    assert promises == []


def test_extract_commitment_creates_promise():
    todos, promises = extract_from_item(
        _item("I'll share the updated vendor invoice by tomorrow.", sender="Ravi"), TODAY)
    assert len(todos) == 1
    assert todos[0].title == "Share the updated vendor invoice"
    assert todos[0].due == "2026-12-17"
    assert todos[0].owner == "Ravi"
    assert len(promises) == 1
    assert promises[0].promisor == "Ravi"
    assert promises[0].todo_id == todos[0].id


def test_extract_owed_tracks_who_owes_you():
    todos, promises = extract_from_item(
        _item("Karthik owes us the launch plan.", kind=SourceKind.SLACK,
              sender="Dev"), TODAY)
    assert len(todos) == 1
    assert todos[0].title == "The launch plan"
    assert todos[0].owed_by == "Karthik"
    assert len(promises) == 1
    assert promises[0].promisor == "Karthik"
    assert promises[0].promisee == "you"


def test_extract_todo_marker_and_notes_speakers():
    item = SourceItem(
        kind=SourceKind.NOTES, source_id="n1", sender="Ana Sharma",
        subject="Weekly sync",
        body=("Ana: I'll send the pricing proposal by Friday.\n"
              "You: I promise to share the hiring plan by Monday.\n"
              "Action: follow up with the design team about the homepage."),
        thread="Weekly sync")
    todos, promises = extract_from_item(item, TODAY)
    titles = {t.title for t in todos}
    assert titles == {
        "Send the pricing proposal",
        "Share the hiring plan",
        "Follow up with the design team about the homepage",
    }
    by_title = {t.title: t for t in todos}
    assert by_title["Send the pricing proposal"].owner == "Ana"
    assert by_title["Send the pricing proposal"].due == "2026-12-18"
    assert by_title["Share the hiring plan"].owner == ""  # "You:" = the user
    assert by_title["Share the hiring plan"].due == "2026-12-21"
    assert len(promises) == 2


def test_extract_urgent_hint_and_area():
    todos, _ = extract_from_item(
        _item("Urgent — the client demo is blocked until we fix the login bug. "
              "Could you check the login flow today?",
              kind=SourceKind.SLACK, sender="Meera"), TODAY)
    assert len(todos) == 1
    assert todos[0].title == "Check the login flow"
    assert todos[0].due == "2026-12-16"
    assert todos[0].priority == Priority.P0
    assert todos[0].area == "sales"  # "client" / "demo" wording
    assert detect_area("please review the invoice") == "ops"
    assert detect_priority_hint("this is urgent") == Priority.P0


def test_extract_dedupes_same_item():
    todos, _ = extract_from_item(
        _item("Can you please send me the Q4 sales numbers by Friday? "
              "Please send me the Q4 sales numbers by Friday."), TODAY)
    assert len(todos) == 1


# ---------------------------------------------------------------- prioritize
def test_prioritize_bands_and_order():
    overdue = Todo(id="a", title="Overdue report", due="2026-12-10")
    today_item = Todo(id="b", title="Check login flow", due="2026-12-16",
                      priority=Priority.P0)
    later = Todo(id="c", title="Someday idea", due="2027-01-15")
    ordered = prioritize([later, today_item, overdue], TODAY)
    assert [t.id for t in ordered] == ["a", "b", "c"]
    assert ordered[0].priority == Priority.P0
    assert ordered[0].due_label == "Now"
    assert ordered[1].due_label == "Today"
    assert ordered[2].due_label == "Later"
    assert band_for_score(80) == Priority.P0
    assert band_for_score(60) == Priority.P1
    assert band_for_score(40) == Priority.P2
    assert band_for_score(10) == Priority.P3
    assert due_bucket("2026-12-16", TODAY) == "Today"
    assert due_bucket("2026-12-20", TODAY) == "This week"
    assert due_bucket("", TODAY) == "Later"
    assert score_todo(overdue, TODAY) > score_todo(later, TODAY)


# ---------------------------------------------------------------- store
def test_store_merge_dedupes_and_keeps_done(tmp_path):
    store = Store(tmp_path / "store.json")
    item = _item("Can you please send me the Q4 sales numbers by Friday?")
    todos, promises = extract_from_item(item, TODAY)
    assert store.merge_todos(todos, TODAY)["added"] == 1
    assert store.merge_todos(todos, TODAY)["added"] == 0  # re-ingest: no dup
    store.merge_promises(promises)
    assert len(store.todos) == 1
    todo = next(iter(store.todos.values()))
    assert store.complete_todo(todo.id, reason="sent it")
    assert store.get_todo(todo.id).status == TodoStatus.DONE
    # done stays done even if the same item is re-ingested
    assert store.merge_todos(todos, TODAY)["added"] == 0
    assert store.get_todo(todo.id).status == TodoStatus.DONE
    # persists across reload
    store2 = Store(tmp_path / "store.json")
    assert len(store2.todos) == 1
    assert store2.get_todo(todo.id).status == TodoStatus.DONE


def test_store_views_and_search(tmp_path):
    store = Store(tmp_path / "store.json")
    t1 = Todo(id="1", title="Send report", status=TodoStatus.ACTIVE)
    t2 = Todo(id="2", title="Wait for Karthik", status=TodoStatus.MONITORING,
              owed_by="Karthik")
    store.todos = {"1": t1, "2": t2}
    assert [t.id for t in store.list_todos("active", TODAY)] == ["1"]
    assert [t.id for t in store.list_todos("monitoring", TODAY)] == ["2"]
    assert len(store.list_todos("all", TODAY)) == 2
    assert [t.id for t in store.search_todos("karthik", TODAY)] == ["2"]
    assert store.snooze_todo("1", "2026-12-20")
    assert store.get_todo("1").status == TodoStatus.SNOOZED


def test_store_completion_evidence(tmp_path):
    store = Store(tmp_path / "store.json")
    todos, _ = extract_from_item(
        _item("Can you please send me the Q4 sales numbers by Friday?"), TODAY)
    store.merge_todos(todos, TODAY)
    done = store.check_completion_evidence(
        ["Just sent the Q4 sales numbers to Ana."])
    assert len(done) == 1
    assert store.get_todo(done[0]).status == TodoStatus.DONE


# ---------------------------------------------------------------- approval
def test_approval_gate_blocks_until_approved(tmp_path):
    store = Store(tmp_path / "store.json")
    gate = ApprovalGate(store)
    draft = gate.create_draft("follow_up_email", "Following up: X", "Hi — ...",
                              target="Ana", todo_id="td_1")
    assert draft.status == "pending"
    assert gate.pending() == [draft]
    # destructive kinds need an approved draft
    assert gate.require_approval("send") is True
    assert gate.require_approval("send", draft.id) is True
    assert gate.approve(draft.id, by="tester") is not None
    assert gate.require_approval("send", draft.id) is False
    assert gate.approve(draft.id) is None  # already decided
    assert gate.deny(draft.id) is None


def test_draft_follow_up_is_template_without_provider():
    todo = Todo(id="x", title="Send the report", due="2026-12-18",
                owed_by="Ana")
    subject, body = draft_follow_up(todo)
    assert "Send the report" in subject
    assert "Ana" in body and "2026-12-18" in body
    subject2, _ = draft_delegation(todo, "Karthik")
    assert "Karthik" in subject2 or "Handing over" in subject2


# ---------------------------------------------------------------- briefs
def _brief_store(tmp_path):
    store = Store(tmp_path / "store.json")
    items = load_samples()
    for item in items:
        todos, promises = extract_from_item(item, TODAY)
        store.merge_todos(todos, TODAY)
        store.merge_promises(promises)
    store.save()
    return store


def test_morning_brief_lists_first_item(tmp_path):
    store = _brief_store(tmp_path)
    brief = morning_brief(store, TODAY)
    assert "Check the login flow" in brief  # P0, due today: first
    assert "Surfaced" in brief
    assert "Do first:" in brief


def test_meeting_prep_finds_promises(tmp_path):
    store = _brief_store(tmp_path)
    prep = meeting_prep(store, "Ana", TODAY)
    assert "Send the pricing proposal" in prep
    assert meeting_prep(store, "Nobody Here", TODAY).endswith("Nothing on record about this person yet.")


def test_evening_summary(tmp_path):
    store = _brief_store(tmp_path)
    summary = evening_summary(store, TODAY)
    assert "Still open" in summary
    assert "Check the login flow" in summary


# ---------------------------------------------------------------- providers
def test_mock_provider_offline():
    p = MockProvider()
    assert "brief" in p.complete("give me a morning brief").lower()
    assert get_provider("mock").name == "mock"
    assert get_provider("ollama").name == "ollama"
    with pytest.raises(ValueError):
        get_provider("nope")
    with pytest.raises(ValueError):
        ApiKeyProvider(api_key="")  # empty key is refused


# ---------------------------------------------------------------- ingest
def test_load_samples_and_notes_import(tmp_path):
    items = load_samples()
    assert len(items) == 7
    kinds = {i.kind for i in items}
    assert kinds == {SourceKind.EMAIL, SourceKind.SLACK, SourceKind.NOTES}
    notes = tmp_path / "sync.md"
    notes.write_text("## Weekly sync\nAna: I'll send the proposal by Friday.\n\n## Planning\nTODO: book the venue.\n")
    imported = import_notes_file(notes)
    assert len(imported) == 2
    assert imported[0].thread == "Weekly sync"
    assert "proposal" in imported[0].body
    with pytest.raises(FileNotFoundError):
        import_notes_file(tmp_path / "missing.md")


def test_demo_end_to_end(tmp_path):
    from keepword.demo import run_demo
    result = run_demo(tmp_path / "demo-store.json", TODAY)
    assert result["ingested"] == 7
    assert result["todos_added"] == 10
    assert result["promises_added"] == 5
    assert result["active"] == 10
    assert result["counters"]["surfaced"] == 10


def test_demo_cli_prints_on_windows_cp1252_console(tmp_path, monkeypatch):
    """Regression: a Windows console defaults to cp1252, which cannot
    encode the arrows/dashes the demo prints ('→', '—'). main() must
    switch stdout to UTF-8 so `python -m keepword demo` does not crash
    there (CI failed on this exact error)."""
    import io
    import sys
    from keepword.__main__ import main
    monkeypatch.chdir(tmp_path)
    buf = io.BytesIO()
    cp1252_out = io.TextIOWrapper(buf, encoding="cp1252")
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = cp1252_out
    try:
        assert main(["demo"]) == 0
    finally:
        sys.stdout, sys.stderr = old_out, old_err
        cp1252_out.flush()
    assert "→" in buf.getvalue().decode("utf-8")


# ---------------------------------------------------------------- MCP
def _mcp(tmp_path):
    store = _brief_store(tmp_path)
    return MCPServer(store, "mock")


def test_mcp_initialize_and_tools_list(tmp_path):
    server = _mcp(tmp_path)
    resp = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert resp["result"]["serverInfo"]["name"] == "keepword"
    assert resp["result"]["serverInfo"]["version"] == __version__
    resp = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in resp["result"]["tools"]}
    assert {"list_todos", "get_todo", "search_todos", "ask", "add_todo",
            "create_draft", "approve_draft", "get_brief"} <= names


def test_mcp_list_search_ask(tmp_path):
    server = _mcp(tmp_path)
    resp = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "list_todos", "arguments": {"view": "active"}}})
    todos = json.loads(resp["result"]["content"][0]["text"])
    assert len(todos) == 10
    assert todos[0]["title"] == "Check the login flow"
    assert todos[0]["priority"] == "P0"
    resp = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                          "params": {"name": "search_todos", "arguments": {"query": "Karthik"}}})
    found = json.loads(resp["result"]["content"][0]["text"])
    assert found and all("karthik" in json.dumps(f).lower() for f in found)
    resp = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                          "params": {"name": "ask", "arguments": {"question": "what should I do first?"}}})
    assert "Check the login flow" in resp["result"]["content"][0]["text"]


def test_mcp_draft_needs_approval(tmp_path):
    server = _mcp(tmp_path)
    todo_id = server.store.list_todos("active", TODAY)[0].id
    resp = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "create_draft",
                                     "arguments": {"todo_id": todo_id, "recipient": "Meera"}}})
    text = resp["result"]["content"][0]["text"]
    assert "pending approval, nothing sent" in text
    draft_id = next(iter(server.store.drafts))
    resp = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                          "params": {"name": "approve_draft",
                                     "arguments": {"draft_id": draft_id}}})
    assert "approved" in resp["result"]["content"][0]["text"]


def test_mcp_unknown_method_and_resources(tmp_path):
    server = _mcp(tmp_path)
    resp = server.handle({"jsonrpc": "2.0", "id": 9, "method": "nope/nothing"})
    assert resp["error"]["code"] == -32601
    resp = server.handle({"jsonrpc": "2.0", "id": 10, "method": "resources/read",
                          "params": {"uri": "keepword://brief"}})
    assert "Check the login flow" in resp["result"]["contents"][0]["text"]


# ---------------------------------------------------------------- sending (13)
def test_mock_transport_records_email_and_slack():
    from keepword.send import MockTransport, get_transport
    mock = MockTransport()
    r1 = mock.send_email("ana@example.com", "Following up: X", "Hi Ana — ...")
    r2 = mock.post_slack("#general", "Hello team")
    assert r1["ok"] and r2["ok"]
    assert len(mock.sent) == 2
    assert mock.sent[0] == {"via": "email", "to": "ana@example.com",
                            "subject": "Following up: X", "body": "Hi Ana — ..."}
    assert mock.sent[1]["via"] == "slack" and mock.sent[1]["channel"] == "#general"
    assert get_transport("mock").name == "mock"
    assert get_transport("live").name == "live"
    with pytest.raises(ValueError):
        get_transport("carrier-pigeon")


def test_send_refused_until_approved(tmp_path):
    from keepword.send import MockTransport
    store = Store(tmp_path / "store.json")
    gate = ApprovalGate(store)
    draft = gate.create_draft("follow_up_email", "Following up: X", "Hi — ...",
                              target="Ana", todo_id="td_1",
                              via="email", address="ana@example.com")
    mock = MockTransport()
    assert gate.send_approved(draft.id, mock) is None  # still pending: refused
    assert mock.sent == []
    assert store.drafts[draft.id].status == "pending"
    assert any(h["event"] == "send_blocked" for h in store.history)
    gate.deny(draft.id)
    assert gate.send_approved(draft.id, mock) is None  # denied: refused too
    assert mock.sent == []


def test_send_approved_mock_email_and_slack(tmp_path):
    from keepword.send import MockTransport
    store = Store(tmp_path / "store.json")
    gate = ApprovalGate(store)
    mock = MockTransport()
    d1 = gate.create_draft("follow_up_email", "Following up: X", "Hi Ana — ...",
                           target="Ana", todo_id="td_1",
                           via="email", address="ana@example.com")
    gate.approve(d1.id, by="tester")
    result = gate.send_approved(d1.id, mock)
    assert result["ok"] and result["transport"] == "mock"
    assert store.drafts[d1.id].status == "sent"
    assert any(h["event"] == "sent" for h in store.history)
    assert gate.send_approved(d1.id, mock) is None  # already sent: no re-send
    d2 = gate.create_draft("follow_up", "Ping: Y", "Hi team — ...",
                           target="#general", todo_id="td_2",
                           via="slack", address="#general")
    gate.approve(d2.id, by="tester")
    result2 = gate.send_approved(d2.id, mock)
    assert result2["ok"] and result2["via"] == "slack"
    assert len(mock.sent) == 2


def test_send_needs_channel_and_valid_address(tmp_path):
    from keepword.send import MockTransport
    store = Store(tmp_path / "store.json")
    gate = ApprovalGate(store)
    mock = MockTransport()
    d = gate.create_draft("follow_up_email", "Following up: X", "Hi — ...",
                          target="Ana", todo_id="td_1")  # no via/address
    gate.approve(d.id)
    with pytest.raises(ValueError):
        gate.send_approved(d.id, mock)  # no channel at all
    assert store.drafts[d.id].status == "approved"  # stays approved: retryable
    d2 = gate.create_draft("follow_up_email", "Following up: Y", "Hi — ...",
                           target="Ana", todo_id="td_2",
                           via="email", address="not-an-email")
    gate.approve(d2.id)
    with pytest.raises(ValueError):
        gate.send_approved(d2.id, mock)
    assert store.drafts[d2.id].status == "approved"


def test_live_senders_refuse_without_credentials(monkeypatch):
    from keepword.send import GmailSender, LiveTransport, SlackPoster
    for var in ("KEEPWORD_GMAIL_USER", "KEEPWORD_GMAIL_APP_PASSWORD",
                "KEEPWORD_SLACK_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    assert GmailSender().configured() is False
    with pytest.raises(ValueError):
        GmailSender().send_email("a@b.com", "S", "B")  # no creds, no network
    assert SlackPoster().configured() is False
    with pytest.raises(ValueError):
        SlackPoster().post_slack("#general", "hi")  # no creds, no network
    assert LiveTransport().configured() is False


# ---------------------------------------------------------------- delegation (14)
def test_delegation_draft_monitoring_then_send(tmp_path):
    from keepword.approval import create_delegation
    from keepword.send import MockTransport
    store = Store(tmp_path / "store.json")
    todo = Todo(id="td_9", title="Prepare the launch checklist", due="2026-12-18")
    store.merge_todos([todo], TODAY)
    gate = ApprovalGate(store)
    draft = create_delegation(store, todo, "Karthik",
                              via="slack", address="#general")
    assert draft.kind == "delegate" and draft.status == "pending"
    assert store.get_todo("td_9").status == TodoStatus.MONITORING
    assert store.list_todos("monitoring", TODAY)[0].id == "td_9"
    mock = MockTransport()
    assert gate.send_approved(draft.id, mock) is None  # pending: refused
    gate.approve(draft.id, by="tester")
    result = gate.send_approved(draft.id, mock)
    assert result["ok"] and mock.sent[0]["via"] == "slack"
    assert store.drafts[draft.id].status == "sent"
    assert store.get_todo("td_9").status == TodoStatus.MONITORING  # still tracked


# ---------------------------------------------------------------- nudges (17)
def test_find_urgent_only_p0_and_overdue(tmp_path):
    from keepword.notify import find_urgent
    store = Store(tmp_path / "store.json")
    p0 = Todo(id="u1", title="Fix login now", due="2026-12-16", priority=Priority.P0)
    overdue = Todo(id="u2", title="Send last week's report", due="2026-12-10",
                   priority=Priority.P2)
    soon = Todo(id="u3", title="Send pricing proposal", due="2026-12-17",
                priority=Priority.P1)
    later = Todo(id="u4", title="Someday idea", due="2027-01-15", priority=Priority.P3)
    done_p0 = Todo(id="u5", title="Done urgent", due="2026-12-16",
                   priority=Priority.P0, status=TodoStatus.DONE)
    store.todos = {t.id: t for t in (p0, overdue, soon, later, done_p0)}
    assert {t.id for t in find_urgent(store, TODAY)} == {"u1", "u2"}


def test_nudge_fires_only_for_urgent(tmp_path):
    from keepword.notify import MockNotifier, nudge_urgent
    store = Store(tmp_path / "store.json")
    store.todos = {
        "u1": Todo(id="u1", title="Fix login now", due="2026-12-16", priority=Priority.P0),
        "u2": Todo(id="u2", title="Someday idea", due="2027-01-15", priority=Priority.P3),
    }
    mock = MockNotifier()
    results = nudge_urgent(store, TODAY, notifier=mock)
    assert len(results) == 1
    assert results[0]["ok"] is True
    assert len(mock.notifications) == 1
    assert "Fix login now" in mock.notifications[0]["title"]
    # Nothing urgent at all: no notifications, no errors.
    calm = Store(tmp_path / "calm.json")
    calm.todos = {"u2": Todo(id="u2", title="Someday idea", due="2027-01-15",
                             priority=Priority.P3)}
    mock2 = MockNotifier()
    assert nudge_urgent(calm, TODAY, notifier=mock2) == []
    assert mock2.notifications == []


def test_real_notifiers_fail_gracefully_without_raising():
    import sys
    from keepword.notify import (ConsoleNotifier, LinuxNotifier,
                                 MacNotifier, WindowsToastNotifier,
                                 get_notifier)
    # Each real notifier must report success/failure, never raise.
    # Whether it succeeds depends on the platform: on Windows
    # PowerShell is present, so the toast notifier works; on this
    # Linux box PowerShell/osascript are absent, so they report failure.
    win = WindowsToastNotifier()
    assert win.notify("T", "B")["ok"] is (True if win.available() else False)
    mac = MacNotifier()
    assert mac.notify("T", "B")["ok"] is (True if mac.available() else False)
    # notify-send may or may not exist here; either way it must not raise.
    result = LinuxNotifier().notify("T", "B")
    assert isinstance(result.get("ok"), bool)
    assert ConsoleNotifier().notify("T", "B")["ok"] is True
    assert get_notifier("mock").name == "mock"
    assert get_notifier("console").name == "console"
    assert get_notifier("auto").name in ("windows-toast", "mac-notification",
                                         "linux-notify-send", "console")
    with pytest.raises(ValueError):
        get_notifier("smoke-signals")


# ---------------------------------------------------------------- CLI send / delegate / nudge
def test_cli_send_delegate_nudge_flow(tmp_path, capsys):
    from keepword.__main__ import main
    store_path = str(tmp_path / "store.json")
    assert main(["--store", store_path, "run", "--samples"]) == 0
    store = Store(tmp_path / "store.json")
    todo = store.list_todos("active", TODAY)[0]
    # Draft with a channel, then send BEFORE approval: refused.
    assert main(["--store", store_path, "draft", todo.id,
                 "--to", "Meera", "--via", "slack", "--address", "#general"]) == 0
    store = Store(tmp_path / "store.json")  # reload: the CLI saved the draft
    draft_id = next(iter(store.drafts))
    assert main(["--store", store_path, "send", draft_id]) == 1
    assert main(["--store", store_path, "approve", draft_id]) == 0
    assert main(["--store", store_path, "send", draft_id]) == 0  # mock: recorded
    out = capsys.readouterr().out
    assert "Sent (mock via slack" in out
    store3 = Store(tmp_path / "store.json")
    assert store3.drafts[draft_id].status == "sent"
    # Delegate another to-do: draft + Monitoring, then nudge (mock).
    todo2 = store3.list_todos("active", TODAY)[0]
    assert main(["--store", store_path, "delegate", todo2.id,
                 "--to", "Karthik", "--via", "email",
                 "--address", "karthik@example.com"]) == 0
    store4 = Store(tmp_path / "store.json")
    assert store4.get_todo(todo2.id).status == TodoStatus.MONITORING
    assert main(["--store", store_path, "nudge", "--notifier", "mock"]) == 0
    out = capsys.readouterr().out
    assert "Nudged:" in out  # the P0 item fires


def test_mcp_send_draft_tool(tmp_path):
    server = _mcp(tmp_path)
    todo_id = server.store.list_todos("active", TODAY)[0].id
    resp = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "create_draft",
                                     "arguments": {"todo_id": todo_id, "recipient": "Meera"}}})
    assert "pending approval" in resp["result"]["content"][0]["text"]
    draft_id = next(iter(server.store.drafts))
    # Unapproved: refused.
    resp = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                          "params": {"name": "send_draft",
                                     "arguments": {"draft_id": draft_id}}})
    assert "Refused" in resp["result"]["content"][0]["text"]
    # Approve, then send via mock (with a channel override).
    server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                   "params": {"name": "approve_draft",
                              "arguments": {"draft_id": draft_id}}})
    resp = server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                          "params": {"name": "send_draft",
                                     "arguments": {"draft_id": draft_id,
                                                   "transport": "mock",
                                                   "via": "slack",
                                                   "address": "#general"}}})
    assert "Sent (mock via slack" in resp["result"]["content"][0]["text"]
    assert server.store.drafts[draft_id].status == "sent"


def test_demo_shows_mock_send_and_nudges(tmp_path):
    from keepword.demo import run_demo
    result = run_demo(tmp_path / "demo-store.json", TODAY)
    assert result["mock_sends"] == 1  # draft approved + sent via mock
    # Two P0 items: "Check the login flow" (due today) and "Share the
    # updated vendor invoice" (due tomorrow, P1 hint + promise = score 77).
    assert result["nudges"] == 2
    assert result["events"] == 4  # mock sample calendar events merged


# ---------------------------------------------------------------- calendar (21)
SAMPLE_ICS = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:evt-1@example.com
DTSTART:20261217T100000Z
DTEND:20261217T103000Z
SUMMARY:Weekly sync with Ana
DESCRIPTION:Ana: I'll send the pricing proposal by Friday. Please review
  the deck before the call.
LOCATION:Room 4 / Meet
ATTENDEE;CN=Ana Sharma:mailto:ana@example.com
ATTENDEE:mailto:ravi@example.com
END:VEVENT
BEGIN:VEVENT
UID:evt-2@example.com
DTSTART;VALUE=DATE:20261221
SUMMARY:Board meeting
DESCRIPTION:Q4 numbers review.
END:VEVENT
END:VCALENDAR
"""


def test_ics_parser_parses_events():
    from keepword.calendar import event_date, event_time_label, parse_ics
    events = parse_ics(SAMPLE_ICS)
    assert len(events) == 2
    sync, board = events
    assert sync.title == "Weekly sync with Ana"
    assert sync.start == "2026-12-17T10:00:00"
    assert sync.end == "2026-12-17T10:30:00"
    assert sync.location == "Room 4 / Meet"
    assert "pricing proposal by Friday" in sync.description
    assert "review the deck before the call" in sync.description  # folded line joined
    assert sync.attendees == ["Ana Sharma", "Ravi"]
    assert event_date(sync) == date(2026, 12, 17)
    assert event_time_label(sync) == "10:00"
    assert board.start == "2026-12-21"  # all-day event
    assert event_time_label(board) == ""
    assert parse_ics("not a calendar at all") == []


def test_calendar_events_extract_todos(tmp_path):
    from keepword.calendar import events_to_source_items, parse_ics
    events = parse_ics(SAMPLE_ICS)
    items = events_to_source_items(events)
    assert len(items) == 2
    assert items[0].kind == SourceKind.CALENDAR
    todos, promises = extract_from_item(items[0], TODAY)
    titles = {t.title for t in todos}
    assert "Send the pricing proposal" in titles
    assert "Review the deck before the call" in titles
    assert len(promises) == 1  # Ana's commitment


def test_store_merge_events_dedupes_and_persists(tmp_path):
    from keepword.calendar import sample_events
    store = Store(tmp_path / "store.json")
    events = sample_events()
    assert store.merge_events(events)["added"] == 4
    assert store.merge_events(events)["added"] == 0  # re-sync: no dup
    assert len(store.upcoming_events(TODAY, days=7)) == 4
    assert len(store.upcoming_events(TODAY, days=0)) == 1  # today's standup only
    store.save()
    store2 = Store(tmp_path / "store.json")
    assert len(store2.events) == 4
    assert store2.upcoming_events(TODAY, days=7)[0].title == "Daily standup"


def test_calendar_connectors_refuse_without_credentials(monkeypatch):
    from keepword.calendar import (GoogleCalendarApiConnector,
                                   ICSCalendarConnector,
                                   OutlookCalendarApiConnector)
    for var in ("KEEPWORD_CALENDAR_ICS_URLS", "KEEPWORD_GOOGLE_CALENDAR_TOKEN",
                "KEEPWORD_OUTLOOK_CALENDAR_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    assert ICSCalendarConnector().configured() is False
    assert GoogleCalendarApiConnector().configured() is False
    assert OutlookCalendarApiConnector().configured() is False
    with pytest.raises(ValueError):
        ICSCalendarConnector().fetch()  # no feeds, no network
    with pytest.raises(ValueError):
        GoogleCalendarApiConnector().fetch()  # no token, no network
    with pytest.raises(ValueError):
        OutlookCalendarApiConnector().fetch()  # no token, no network


def test_meeting_prep_and_brief_use_calendar(tmp_path):
    from keepword.calendar import sample_events
    store = _brief_store(tmp_path)
    store.merge_events(sample_events())
    store.save()
    prep = meeting_prep(store, "Ana", TODAY)
    assert "Upcoming meetings with them:" in prep
    assert "Weekly sync with Ana" in prep
    assert "Board meeting" in prep
    assert "Send the pricing proposal" in prep  # promises still there
    brief = morning_brief(store, TODAY)
    assert "Today's meetings:" in brief
    assert "Daily standup" in brief
    assert "09:30" in brief
    # A person with no meetings and no to-dos: still the honest answer.
    assert meeting_prep(store, "Nobody Here", TODAY).endswith(
        "Nothing on record about this person yet.")


def test_cli_calendar_flow(tmp_path, capsys):
    from keepword.__main__ import main
    store_path = str(tmp_path / "store.json")
    assert main(["--store", store_path, "run", "--samples",
                 "--calendar-samples"]) == 0
    store = Store(tmp_path / "store.json")
    assert len(store.events) == 4
    assert main(["--store", store_path, "calendar", "--days", "7"]) == 0
    out = capsys.readouterr().out
    assert "Weekly sync with Ana" in out
    assert "Board meeting" in out
    # Prep now knows about Ana's meetings.
    assert main(["--store", store_path, "prep", "Ana"]) == 0
    out = capsys.readouterr().out
    assert "Upcoming meetings with them:" in out


# ---------------------------------------------------------------- voice (22)
def test_mock_voice_round_trip(tmp_path):
    from keepword.mcp_server import MCPServer
    from keepword.voice import MockVoiceProvider, voice_round_trip
    store = _brief_store(tmp_path)
    server = MCPServer(store, "mock")
    voice = MockVoiceProvider(scripted=["what should I do first?"])
    result = voice_round_trip(server._ask, voice)
    assert result["heard"] == "what should I do first?"
    assert "Check the login flow" in result["answer"]  # the P0 item first
    assert result["speak"]["ok"] is True
    assert len(voice.spoken) == 1
    assert "Check the login flow" in voice.spoken[0]
    # Nothing heard: honest failure, no crash.
    empty = MockVoiceProvider(scripted=[])
    result2 = voice_round_trip(server._ask, empty)
    assert result2["heard"] == "" and result2["speak"]["ok"] is False


def test_system_tts_and_local_stt_never_raise(tmp_path, monkeypatch):
    from keepword.voice import LocalSTT, SystemTTS, get_voice_provider
    tts = SystemTTS()
    result = tts.speak("hello")
    assert isinstance(result.get("ok"), bool)  # speaks if engine exists, else reports
    stt = LocalSTT()
    # Missing file: clean failure, no crash.
    assert stt.transcribe_file(str(tmp_path / "nope.wav"))["ok"] is False
    # No engine installed on this box: reports unavailable, never raises.
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.delenv("KEEPWORD_VOSK_MODEL", raising=False)
    assert LocalSTT().available() is False
    assert LocalSTT().transcribe_file(str(tmp_path / "x.wav"))["ok"] is False
    assert get_voice_provider("mock").name == "mock"
    assert get_voice_provider("local").name == "local"
    with pytest.raises(ValueError):
        get_voice_provider("parrot")


def test_cli_voice_command(tmp_path, capsys):
    from keepword.__main__ import main
    store_path = str(tmp_path / "store.json")
    assert main(["--store", store_path, "run", "--samples"]) == 0
    assert main(["--store", store_path, "voice",
                 "--text", "what should I do first?",
                 "--provider", "mock"]) == 0
    out = capsys.readouterr().out
    assert "Heard: what should I do first?" in out
    assert "Check the login flow" in out
    assert "Spoken (mock)" in out
    # ask --voice speaks the answer too (mock provider records it).
    assert main(["--store", store_path, "ask", "what should I do first?",
                 "--voice"]) == 0
    out = capsys.readouterr().out
    assert "Spoken:" in out


# ---------------------------------------------------------------- live mic capture
def _loud(n=5):
    from keepword.voice import _loud_frame
    return [_loud_frame() for _ in range(n)]


def _silent(n=20):
    from keepword.voice import _silent_frame
    return [_silent_frame() for _ in range(n)]


def test_mock_mic_pipeline_end_to_end(tmp_path):
    """Mic frames → STT → Ask → TTS, fully offline with mocks."""
    from keepword.mcp_server import MCPServer
    from keepword.voice import (MockMicSource, MockSTT, listen_once,
                                voice_round_trip)
    store = _brief_store(tmp_path)
    server = MCPServer(store, "mock")
    mic = MockMicSource(frames=_loud(5) + _silent(3))
    stt = MockSTT("what should I do first?")
    heard = listen_once(mic, stt)
    assert heard["ok"] is True
    assert heard["text"] == "what should I do first?"
    assert heard["frames"] == 8  # 5 loud + 3 silent that end the phrase
    assert stt.calls == [8]
    # The same transcript drives the Ask flow and the spoken reply.
    from keepword.voice import MockVoiceProvider
    voice = MockVoiceProvider(scripted=[heard["text"]])
    result = voice_round_trip(server._ask, voice)
    assert "Check the login flow" in result["answer"]
    assert "Check the login flow" in voice.spoken[0]


def test_listen_once_stops_on_silence():
    from keepword.voice import MockMicSource, MockSTT, listen_once
    mic = MockMicSource(frames=_loud(3) + _silent(20))
    result = listen_once(mic, MockSTT("hello"), silence_seconds=0.3)
    assert result["ok"] is True
    assert result["frames"] == 6  # 3 loud + 3 silent (0.3 s) — stops early


def test_listen_once_max_seconds_caps_capture():
    from keepword.voice import MockMicSource, MockSTT, listen_once
    mic = MockMicSource(frames=_loud(100))
    result = listen_once(mic, MockSTT("hello"), max_seconds=0.3)
    assert result["ok"] is True
    assert result["frames"] == 3  # 0.3 s of 100 ms chunks


def test_listen_once_only_silence_hears_nothing():
    from keepword.voice import MockMicSource, MockSTT, listen_once
    result = listen_once(MockMicSource(frames=_silent(10)), MockSTT("hello"))
    assert result["ok"] is False
    assert result["text"] == ""
    assert "only silence" in result["detail"]


def test_no_mic_refuses_cleanly():
    from keepword.voice import (LiveVoiceProvider, NoMicSource, listen_once)
    mic = NoMicSource("no microphone capture library installed — install it "
                      "with: pip install sounddevice")
    assert mic.available() is False
    assert "pip install sounddevice" in mic.reason()
    result = listen_once(mic, None)
    assert result["ok"] is False
    assert "microphone not available" in result["detail"]
    assert "pip install sounddevice" in result["detail"]
    # The live provider with no mic: listen() returns "" honestly.
    provider = LiveVoiceProvider(mic=mic)
    assert provider.available() is False
    assert provider.listen() == ""
    assert "microphone not available" in provider.last_listen["detail"]


def test_no_stt_engine_refuses_cleanly(tmp_path, monkeypatch):
    """Mic works, but nothing can transcribe: clean refusal, no crash."""
    import wave as wave_mod
    from keepword.voice import LocalSTT, MockMicSource, listen_once, write_wav
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.delenv("KEEPWORD_VOSK_MODEL", raising=False)
    stt = LocalSTT()
    assert stt.available() is False
    result = listen_once(MockMicSource(frames=_loud(5) + _silent(3)), stt)
    assert result["ok"] is False
    assert "no local STT engine" in result["detail"]
    # Empty frames: nothing to transcribe, no crash.
    assert stt.transcribe_frames([])["ok"] is False
    # The WAV writer produces a valid 16 kHz mono 16-bit file.
    wav_path = tmp_path / "capture.wav"
    write_wav(_loud(2), wav_path)
    with wave_mod.open(str(wav_path), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 3200


def test_rms_silence_vs_speech():
    from keepword.voice import _loud_frame, _silent_frame, rms
    assert rms(_silent_frame()) == 0.0
    assert rms(_loud_frame()) > 1000.0


def test_live_voice_provider_and_mic_selection(monkeypatch):
    from keepword.voice import (LiveVoiceProvider, MockMicSource,
                                get_mic_source, get_voice_provider)
    assert isinstance(get_voice_provider("live"), LiveVoiceProvider)
    assert get_voice_provider("live").name == "live"
    assert isinstance(get_mic_source("mock"), MockMicSource)
    assert get_mic_source("mock").available() is True
    assert get_mic_source("none").available() is False
    with pytest.raises(ValueError):
        get_mic_source("carrier-pigeon")
    # No capture library on this box: auto selection refuses honestly.
    monkeypatch.setattr("shutil.which", lambda name: None)
    src = get_mic_source("auto")
    assert src.available() is False
    assert "pip install sounddevice" in src.reason()


def test_cli_listen_mock_turn(tmp_path, capsys):
    from keepword.__main__ import main
    store_path = str(tmp_path / "store.json")
    assert main(["--store", store_path, "run", "--samples"]) == 0
    assert main(["--store", store_path, "listen", "--provider", "mock",
                 "--script", "what should I do first?"]) == 0
    out = capsys.readouterr().out
    assert "Heard: what should I do first?" in out
    assert "Check the login flow" in out
    assert "Spoken (mock)" in out
    assert "1 turn(s)" in out


def test_cli_listen_no_mic_exits_1(tmp_path, capsys, monkeypatch):
    from keepword.voice import NoMicSource
    import keepword.voice as voice_mod
    monkeypatch.setattr(
        voice_mod, "get_mic_source",
        lambda name=None: NoMicSource(
            "no microphone capture library installed — install it with: "
            "pip install sounddevice"))
    from keepword.__main__ import main
    store_path = str(tmp_path / "store.json")
    assert main(["--store", store_path, "run", "--samples"]) == 0
    assert main(["--store", store_path, "listen", "--provider", "live"]) == 1
    out = capsys.readouterr().out
    assert "Microphone not available" in out
    assert "pip install sounddevice" in out
    assert "Heard:" not in out  # never pretends to have heard anything


def test_cli_listen_no_stt_exits_1(tmp_path, capsys, monkeypatch):
    import keepword.voice as voice_mod
    from keepword.voice import MockMicSource
    monkeypatch.setattr(voice_mod, "get_mic_source",
                        lambda name=None: MockMicSource())
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.delenv("KEEPWORD_VOSK_MODEL", raising=False)
    from keepword.__main__ import main
    store_path = str(tmp_path / "store.json")
    assert main(["--store", store_path, "run", "--samples"]) == 0
    assert main(["--store", store_path, "listen", "--provider", "live"]) == 1
    out = capsys.readouterr().out
    assert "No local speech-to-text engine found" in out
    assert "pip install openai-whisper" in out
    assert "Heard:" not in out
