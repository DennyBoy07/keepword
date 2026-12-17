"""Tests for the Keepword Slack app (keepword/slack_app.py).

Offline, no credentials, no live Slack account. Signature checks use
a fixture signing secret; the HTTP receiver is exercised over
localhost only, on an ephemeral port.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import urllib.request
from datetime import date

from keepword.models import Todo, TodoStatus
from keepword.send import MockTransport
from keepword.slack_app import (
    answer_query,
    handle_slack_event,
    handle_slash_command,
    make_server,
    post_to_slack,
    sign_slack_request,
    verify_slack_signature,
)
from keepword.store import Store

TODAY = date(2026, 12, 16)
SECRET = "fixture-signing-secret"
NOW = 1765900000.0


def _fixture_store(tmp_path):
    store = Store(tmp_path / "store.json")
    store.todos = {
        "t1": Todo(id="t1", title="Send the Q4 report",
                   due="2026-12-16", source_ref="Slack #general — Ana"),
        "t2": Todo(id="t2", title="Wait for Karthik's deck",
                   status=TodoStatus.MONITORING, owed_by="Karthik",
                   source_ref="Email — Karthik"),
    }
    store.save()
    return store


# ------------------------------------------------------- signature checks
def test_verify_slack_signature_valid():
    body = b'{"type": "url_verification"}'
    ts = str(int(NOW))
    sig = sign_slack_request(SECRET, ts, body)
    assert verify_slack_signature(SECRET, ts, body, sig, now=NOW)


def test_verify_slack_signature_rejects_wrong_secret():
    body = b'{"type": "url_verification"}'
    ts = str(int(NOW))
    sig = sign_slack_request("other-secret", ts, body)
    assert not verify_slack_signature(SECRET, ts, body, sig, now=NOW)


def test_verify_slack_signature_rejects_tampered_body():
    body = b'{"type": "url_verification"}'
    ts = str(int(NOW))
    sig = sign_slack_request(SECRET, ts, body)
    assert not verify_slack_signature(
        SECRET, ts, b'{"type": "url_verification", "x": 1}', sig, now=NOW)


def test_verify_slack_signature_rejects_stale_timestamp():
    body = b"hello"
    old_ts = str(int(NOW) - 3600)  # an hour old — replay
    sig = sign_slack_request(SECRET, old_ts, body)
    assert not verify_slack_signature(SECRET, old_ts, body, sig, now=NOW)


def test_verify_slack_signature_rejects_bad_inputs():
    body = b"hello"
    ts = str(int(NOW))
    sig = sign_slack_request(SECRET, ts, body)
    assert not verify_slack_signature("", ts, body, sig, now=NOW)
    assert not verify_slack_signature(SECRET, ts, body, "", now=NOW)
    assert not verify_slack_signature(SECRET, "not-a-time", body, sig,
                                      now=NOW)
    assert not verify_slack_signature(SECRET, ts, body, "v1=abc", now=NOW)
    # Hand-rolled expected value matches Slack's documented scheme.
    expected = "v0=" + hmac.new(
        SECRET.encode(), f"v0:{ts}:".encode() + body,
        hashlib.sha256).hexdigest()
    assert sig == expected


# ------------------------------------------------------- slash commands
def test_slash_brief_and_empty_default_to_brief(tmp_path):
    store = _fixture_store(tmp_path)
    for text in ("brief", "", "  "):
        reply = handle_slash_command(text, store, TODAY)
        assert "Good morning" in reply
        assert "Send the Q4 report" in reply


def test_slash_ask_searches_the_list(tmp_path):
    store = _fixture_store(tmp_path)
    reply = handle_slash_command("ask karthik", store, TODAY)
    assert "Wait for Karthik" in reply
    reply = handle_slash_command("ask nothing-matches", store, TODAY)
    assert "Nothing on your list matches" in reply


def test_slash_ask_without_question_and_prep(tmp_path):
    store = _fixture_store(tmp_path)
    assert "Ask me about something" in handle_slash_command("ask", store, TODAY)
    assert "Prep for whom" in handle_slash_command("prep", store, TODAY)
    assert "Karthik" in handle_slash_command("prep Karthik", store, TODAY)


def test_slash_help_and_unknown_command(tmp_path):
    store = _fixture_store(tmp_path)
    assert "/keepword brief" in handle_slash_command("help", store, TODAY)
    assert "/keepword brief" in handle_slash_command("nonsense", store, TODAY)


def test_answer_query_limits_and_counts(tmp_path):
    store = _fixture_store(tmp_path)
    assert "Send the Q4 report" in answer_query("report", store, TODAY)
    assert "Nothing on your list matches" in answer_query("zzz", store, TODAY)


# ------------------------------------------------------- events API
def test_event_url_verification(tmp_path):
    store = _fixture_store(tmp_path)
    assert handle_slack_event(
        {"type": "url_verification", "challenge": "abc123"}, store, TODAY) == {
            "challenge": "abc123"}
    assert handle_slack_event({"type": "url_verification"}, store, TODAY) is None


def test_event_app_mention_answers_query(tmp_path):
    store = _fixture_store(tmp_path)
    reply = handle_slack_event(
        {"type": "event_callback",
         "event": {"type": "app_mention", "text": "<@U123> karthik"}},
        store, TODAY)
    assert reply is not None and "Wait for Karthik" in reply["text"]
    # Bare mention with no question gets the brief.
    reply = handle_slack_event(
        {"type": "event_callback",
         "event": {"type": "app_mention", "text": "<@U123>"}},
        store, TODAY)
    assert reply is not None and "Good morning" in reply["text"]


def test_event_message_dm_answers_and_bot_messages_ignored(tmp_path):
    store = _fixture_store(tmp_path)
    reply = handle_slack_event(
        {"type": "event_callback",
         "event": {"type": "message", "text": "report"}},
        store, TODAY)
    assert reply is not None and "Send the Q4 report" in reply["text"]
    # Bot messages, edits and joins must never be answered (no loops).
    for event in ({"type": "message", "text": "hi", "bot_id": "B1"},
                  {"type": "message", "text": "hi", "subtype": "message_changed"},
                  {"type": "message", "text": ""}):
        assert handle_slack_event(
            {"type": "event_callback", "event": event}, store, TODAY) is None
    assert handle_slack_event({"type": "event_callback",
                               "event": {"type": "reaction_added"}},
                              store, TODAY) is None
    assert handle_slack_event({"type": "something_else"}, store, TODAY) is None


# ------------------------------------------------------- outgoing posting
def test_post_to_slack_uses_transport_and_records_nothing_live():
    transport = MockTransport()
    result = post_to_slack("#general", "Hello from Keepword",
                           transport=transport)
    assert result["ok"] is True
    assert transport.sent == [{"via": "slack", "channel": "#general",
                               "text": "Hello from Keepword"}]


# ------------------------------------------------------- live HTTP receiver
def _run_server(tmp_path):
    server = make_server(SECRET, tmp_path / "store.json",
                         host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _signed_post(server, path, body, headers=None, secret=SECRET):
    port = server.server_address[1]
    ts = str(int(__import__("time").time()))
    sig = sign_slack_request(secret, ts, body)
    req_headers = {"X-Slack-Request-Timestamp": ts,
                   "X-Slack-Signature": sig,
                   "Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=body, method="POST",
                                 headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # noqa: BLE001 — expected 401/404
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_server_events_endpoint_verifies_and_answers(tmp_path):
    _fixture_store(tmp_path)
    server, thread = _run_server(tmp_path)
    try:
        assert server.server_address[0] == "127.0.0.1"  # localhost only
        body = json.dumps({"type": "url_verification",
                           "challenge": "xyz"}).encode()
        status, data = _signed_post(server, "/slack/events", body)
        assert status == 200 and data == {"challenge": "xyz"}
        # Wrong secret → 401, no answer.
        status, _ = _signed_post(server, "/slack/events", body,
                                 secret="wrong-secret")
        assert status == 401
        # Unsigned → 401.
        port = server.server_address[1]
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/slack/events", data=body, method="POST")
        try:
            urllib.request.urlopen(req, timeout=5)
            raise AssertionError("unsigned request should not succeed")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_server_slash_command_endpoint(tmp_path):
    _fixture_store(tmp_path)
    server, thread = _run_server(tmp_path)
    try:
        body = b"text=brief&command=%2Fkeepword"
        status, data = _signed_post(
            server, "/slack/commands", body,
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        assert status == 200
        assert data["response_type"] == "in_channel"
        assert "Good morning" in data["text"]
        # Bad JSON on the events endpoint → 400, not a crash.
        status, _ = _signed_post(server, "/slack/events", b"{not json")
        assert status == 400
        # Unknown path → 404.
        status, _ = _signed_post(server, "/slack/nope", b"{}")
        assert status == 404
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_server_slack_retry_gets_fast_ack(tmp_path):
    _fixture_store(tmp_path)
    server, thread = _run_server(tmp_path)
    try:
        body = json.dumps({"type": "url_verification",
                           "challenge": "xyz"}).encode()
        status, data = _signed_post(
            server, "/slack/events", body,
            headers={"X-Slack-Retry-Num": "1"})
        assert status == 200 and data == {"ok": True}
    finally:
        server.shutdown()
        thread.join(timeout=5)
