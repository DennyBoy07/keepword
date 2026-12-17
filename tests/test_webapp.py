"""Tests for the Keepword web dashboard (keepword/webapp.py).

Offline, no credentials. The HTTP server is exercised over localhost
only, on an ephemeral port.
"""
from __future__ import annotations

import threading
import urllib.request
from datetime import date

from keepword.approval import ApprovalGate
from keepword.models import Promise, Todo, TodoStatus
from keepword.store import Store
from keepword.webapp import build_dashboard_html, make_server

TODAY = date(2026, 12, 16)


def _fixture_store(tmp_path):
    store = Store(tmp_path / "store.json")
    store.todos = {
        "t1": Todo(id="t1", title="Send the Q4 report",
                   due="2026-12-16", source_ref="Slack #general — Ana",
                   area="Sales"),
        "t2": Todo(id="t2", title="Wait for Karthik's deck",
                   status=TodoStatus.MONITORING, owed_by="Karthik",
                   source_ref="Email — Karthik"),
        "t3": Todo(id="t3", title="Review contract draft",
                   status=TodoStatus.SNOOZED, snoozed_until="2026-12-20",
                   source_ref="Notes"),
        "t4": Todo(id="t4", title="Book the venue",
                   status=TodoStatus.DONE, done_at="2026-12-16T09:00:00+00:00",
                   source_ref="Email — Priya"),
    }
    store.promises = {
        "p1": Promise(id="p1", text="Send the Q4 report by Friday",
                      promisor="", promisee="Ana", due="2026-12-18",
                      todo_id="t1", source_ref="Slack #general — Ana"),
    }
    gate = ApprovalGate(store)
    gate.create_draft("follow_up_email", "Following up: Q4 report",
                      "Hi Ana — quick follow-up on the Q4 report.",
                      target="Ana", todo_id="t1")
    store.save()
    return store


def _list_section(html_text):
    """Only the to-do list section (between its heading and Promises)."""
    start = html_text.find("<h2>Active")
    if start < 0:
        start = html_text.find("<h2>Monitoring")
    if start < 0:
        start = html_text.find("<h2>Snoozed")
    if start < 0:
        start = html_text.find("<h2>History")
    if start < 0:
        start = html_text.find("<h2>Search results")
    end = html_text.find("<h2>Promises", start)
    return html_text[start:end]


# ------------------------------------------------------- pure HTML builder
def test_dashboard_html_has_views_and_counters(tmp_path):
    store = _fixture_store(tmp_path)
    html_text = build_dashboard_html(store, TODAY)
    assert "Surfaced 1" in html_text
    assert "Done today 1" in html_text
    assert "Monitoring 1" in html_text
    assert "Snoozed 1" in html_text
    for view in ("Active", "Monitoring", "Snoozed", "History"):
        assert view in html_text


def test_dashboard_html_shows_active_items_and_brief(tmp_path):
    store = _fixture_store(tmp_path)
    html_text = build_dashboard_html(store, TODAY)
    assert "Send the Q4 report" in html_text
    assert "Morning brief" in html_text
    assert "Good morning" in html_text


def test_dashboard_html_views_filter(tmp_path):
    store = _fixture_store(tmp_path)
    assert "Wait for Karthik" in _list_section(build_dashboard_html(
        store, TODAY, view="monitoring"))
    assert "Wait for Karthik" not in _list_section(build_dashboard_html(
        store, TODAY, view="active"))
    assert "Book the venue" in _list_section(build_dashboard_html(
        store, TODAY, view="history"))
    assert "Review contract draft" in _list_section(build_dashboard_html(
        store, TODAY, view="snoozed"))


def test_dashboard_html_unknown_view_falls_back_to_active(tmp_path):
    store = _fixture_store(tmp_path)
    html_text = build_dashboard_html(store, TODAY, view="bogus")
    assert "Send the Q4 report" in html_text


def test_dashboard_html_search(tmp_path):
    store = _fixture_store(tmp_path)
    section = _list_section(build_dashboard_html(store, TODAY, search="karthik"))
    assert "Wait for Karthik" in section
    assert "Send the Q4 report" not in section


def test_dashboard_html_meeting_prep(tmp_path):
    store = _fixture_store(tmp_path)
    html_text = build_dashboard_html(store, TODAY, prep_person="Ana")
    assert "Meeting prep" in html_text
    assert "Ana" in html_text


def test_dashboard_html_promises_and_pending_drafts(tmp_path):
    store = _fixture_store(tmp_path)
    html_text = build_dashboard_html(store, TODAY)
    assert "Send the Q4 report by Friday" in html_text
    assert "Drafts awaiting approval (1)" in html_text
    assert "Following up: Q4 report" in html_text
    assert "Approve" in html_text and "Deny" in html_text


def test_dashboard_html_escapes_user_content(tmp_path):
    store = Store(tmp_path / "store.json")
    store.todos = {"x": Todo(id="x", title="<script>alert(1)</script>",
                             source_ref="Slack — <b>Ana</b>")}
    html_text = build_dashboard_html(store, TODAY)
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;" in html_text


# ------------------------------------------------------- live HTTP server
def _run_server(tmp_path):
    server = make_server(tmp_path / "store.json", host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _get(server, path):
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",
                                    timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:  # noqa: BLE001 — expected 404s
        return exc.code, exc.read().decode("utf-8")


def _post(server, path):
    port = server.server_address[1]
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=b"", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:  # noqa: BLE001 — expected 404s
        return exc.code, exc.read().decode("utf-8")


def test_server_serves_dashboard_and_views(tmp_path):
    _fixture_store(tmp_path)
    server, thread = _run_server(tmp_path)
    try:
        assert server.server_address[0] == "127.0.0.1"  # localhost only
        status, body = _get(server, "/")
        assert status == 200
        assert "Send the Q4 report" in body
        status, body = _get(server, "/?view=history")
        assert status == 200
        assert "Book the venue" in body
        status, body = _get(server, "/?q=karthik")
        assert "Wait for Karthik" in _list_section(body)
        assert "Send the Q4 report" not in _list_section(body)
        status, _ = _get(server, "/nope")
        assert status == 404
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_server_approve_button_decides_draft(tmp_path):
    store = _fixture_store(tmp_path)
    draft_id = next(iter(store.drafts))
    server, thread = _run_server(tmp_path)
    try:
        status, _ = _post(server, f"/approve/{draft_id}")
        assert status in (200, 303)  # redirect back home
        reloaded = Store(tmp_path / "store.json")
        assert reloaded.drafts[draft_id].status == "approved"
        # Approving again is refused (already decided).
        status, _ = _post(server, f"/approve/{draft_id}")
        assert status == 404
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_server_deny_button_decides_draft(tmp_path):
    store = _fixture_store(tmp_path)
    draft_id = next(iter(store.drafts))
    server, thread = _run_server(tmp_path)
    try:
        status, _ = _post(server, f"/deny/{draft_id}")
        assert status in (200, 303)
        reloaded = Store(tmp_path / "store.json")
        assert reloaded.drafts[draft_id].status == "denied"
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_server_has_no_send_endpoint(tmp_path):
    """The dashboard must never send: approving is the only POST action."""
    _fixture_store(tmp_path)
    server, thread = _run_server(tmp_path)
    try:
        status, _ = _post(server, "/send/anything")
        assert status == 404
        status, _ = _post(server, "/delete/anything")
        assert status == 404
    finally:
        server.shutdown()
        thread.join(timeout=5)
