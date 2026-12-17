"""Tests for ingest breadth (v0.5.0): Outlook mail (IMAP + Graph),
Teams / iMessage / Discord chat, and native Granola / Fireflies /
Fathom meeting-notes parsers (export files + BYOK API connectors).

No live accounts, no network: every connector gets a fake transport
(fake IMAP class, fake urlopen, or a fixture sqlite database).
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from keepword.discord_ingest import DiscordConnector  # noqa: E402
from keepword.imessage import IMessageConnector, _apple_date_to_iso  # noqa: E402
from keepword.ingest import (  # noqa: E402
    import_notes_file,
    ingest_all,
)
from keepword.models import SourceKind  # noqa: E402
from keepword.notes_parsers import (  # noqa: E402
    FathomApiConnector,
    FirefliesApiConnector,
    GranolaApiConnector,
    detect_notes_format,
    parse_fathom_export,
    parse_fireflies_export,
    parse_granola_export,
    parse_notes_export,
)
from keepword.outlook_mail import (  # noqa: E402
    OutlookGraphMailConnector,
    OutlookMailConnector,
)
from keepword.teams import TeamsConnector  # noqa: E402


# ---------------------------------------------------------- fakes
class FakeIMAP:
    """Fake IMAP server returning two canned messages."""

    def __init__(self, host):
        self.host = host
        self.logged_in = False

    def login(self, user, password):
        assert user == "denny@outlook.com"
        assert password == "app-pass"
        self.logged_in = True
        return "OK", [b"logged in"]

    def select(self, mailbox, readonly=False):
        assert mailbox == "INBOX"
        assert readonly is True
        return "OK", [b"2"]

    def search(self, charset, criterion):
        return "OK", [b"1 2"]

    def fetch(self, msg_id, parts):
        n = msg_id.decode()
        raw = (
            f"From: Ana <ana@example.com>\r\n"
            f"Subject: Outlook msg {n}\r\n"
            f"Date: Tue, 15 Dec 2026 09:00:00 +0000\r\n"
            f"Message-ID: <msg{n}@outlook.com>\r\n"
            "Content-Type: multipart/alternative; boundary=\"B\"\r\n\r\n"
            "--B\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
            f"Plain body {n}. Please send the deck Friday.\r\n"
            "--B\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
            f"<p>HTML body {n}</p>\r\n--B--\r\n"
        ).encode()
        return "OK", [(b"1 (RFC822)", raw)]

    def logout(self):
        self.logged_in = False
        return "OK", [b"bye"]


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        if isinstance(self._payload, (dict, list)):
            return json.dumps(self._payload).encode("utf-8")
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeUrlopen:
    """Fake urlopen dispatching on URL substrings."""

    def __init__(self, routes):
        # routes: list of (substring, payload-or-callable) in order
        self.routes = routes
        self.seen_urls = []

    def __call__(self, req, timeout=30):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.seen_urls.append(url)
        for needle, payload in self.routes:
            if needle in url:
                if callable(payload):
                    payload = payload(req)
                return FakeResponse(payload)
        raise AssertionError(f"unexpected URL in test: {url}")


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


# ------------------------------------------------------- Outlook IMAP
def test_outlook_imap_not_configured_raises():
    with pytest.raises(ValueError, match="Outlook mail not configured"):
        OutlookMailConnector(user="", app_password="").fetch()


def test_outlook_imap_fetch_returns_items():
    conn = OutlookMailConnector(user="denny@outlook.com",
                                app_password="app-pass",
                                imap_class=FakeIMAP)
    assert conn.configured()
    items = conn.fetch()
    assert len(items) == 2
    first = items[0]
    assert first.kind is SourceKind.EMAIL
    assert first.source_id == "outlook-imap:1"
    assert first.subject == "Outlook msg 1"
    assert "Plain body 1" in first.body
    assert "HTML body" not in first.body  # text/plain wins
    assert "send the deck Friday" in first.body
    assert first.thread == "<msg1@outlook.com>"


def test_outlook_imap_limit_respected():
    conn = OutlookMailConnector(user="denny@outlook.com",
                                app_password="app-pass", limit=1,
                                imap_class=FakeIMAP)
    assert len(conn.fetch()) == 1


# ------------------------------------------------------ Outlook Graph
GRAPH_MAIL = {"value": [
    {"id": "g1", "subject": "Graph mail",
     "from": {"emailAddress": {"name": "Bo", "address": "bo@x.com"}},
     "receivedDateTime": "2026-12-15T09:00:00Z",
     "body": {"contentType": "html",
              "content": "<p>Hi<br>Send <b>it</b> Friday</p>"},
     "internetMessageId": "<g1@x>", "conversationId": "c1"},
    {"id": "g2", "subject": "Plain",
     "from": {"emailAddress": {"address": "cy@x.com"}},
     "receivedDateTime": "2026-12-15T10:00:00Z",
     "body": {"contentType": "text", "content": "plain text body"},
     "internetMessageId": "<g2@x>", "conversationId": "c2"},
]}


def test_outlook_graph_not_configured_raises():
    with pytest.raises(ValueError, match="Outlook Graph mail not configured"):
        OutlookGraphMailConnector(token="").fetch()


def test_outlook_graph_fetch_strips_html():
    fake = FakeUrlopen([("graph.microsoft.com", GRAPH_MAIL)])
    items = OutlookGraphMailConnector(token="tok", urlopen=fake).fetch()
    assert len(items) == 2
    assert items[0].source_id == "outlook-graph:g1"
    assert items[0].sender == "Bo"
    assert items[0].body == "Hi\nSend it Friday"
    assert "<p>" not in items[0].body
    assert items[1].sender == "cy@x.com"  # falls back to address
    assert items[1].body == "plain text body"


def test_outlook_graph_error_raises():
    fake = FakeUrlopen([("graph.microsoft.com",
                         {"error": {"message": "Invalid token"}})])
    with pytest.raises(ValueError, match="Microsoft Graph error"):
        OutlookGraphMailConnector(token="bad", urlopen=fake).fetch()


# ------------------------------------------------------------- Teams
TEAMS_CHATS = {"value": [
    {"id": "chat1", "topic": "Q4 planning",
     "members": [{"displayName": "Ana"}, {"displayName": "Bo"}]},
]}
TEAMS_MESSAGES = {"value": [
    {"id": "m1", "messageType": "message",
     "from": {"user": {"displayName": "Ana"}},
     "createdDateTime": "2026-12-15T09:00:00Z",
     "body": {"content": "Ana: I'll send the deck Friday"}},
    {"id": "m2", "messageType": "systemEventMessage",
     "from": {"user": {"displayName": "Teams"}},
     "createdDateTime": "2026-12-15T09:01:00Z",
     "body": {"content": "Bo joined"}},
    {"id": "m3", "messageType": "message",
     "from": {"user": {"displayName": "Bo"}},
     "createdDateTime": "2026-12-15T09:02:00Z",
     "body": {"content": ""}},
]}


def test_teams_not_configured_raises():
    with pytest.raises(ValueError, match="Teams not configured"):
        TeamsConnector(token="").fetch()


def test_teams_fetch_skips_system_and_empty():
    fake = FakeUrlopen([("/me/chats", TEAMS_CHATS),
                        ("/messages", TEAMS_MESSAGES)])
    items = TeamsConnector(token="tok", urlopen=fake).fetch()
    assert len(items) == 1  # system message + empty body skipped
    item = items[0]
    assert item.kind is SourceKind.SLACK
    assert item.source_id == "teams:chat1:m1"
    assert item.sender == "Ana"
    assert "send the deck Friday" in item.body
    assert item.thread == "Ana, Bo"


def test_teams_graph_error_raises():
    fake = FakeUrlopen([("/me/chats", {"error": {"message": "nope"}})])
    with pytest.raises(ValueError, match="Microsoft Graph error"):
        TeamsConnector(token="bad", urlopen=fake).fetch()


# ---------------------------------------------------------- iMessage
def _fixture_chat_db(path):
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, display_name TEXT);
        CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
        CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT,
            date INTEGER, is_from_me INTEGER, handle_id INTEGER,
            item_type INTEGER);
    """)
    con.execute("INSERT INTO handle VALUES (1, '+1-555-0100')")
    con.execute("INSERT INTO handle VALUES (2, 'ana@example.com')")
    con.execute("INSERT INTO chat VALUES (1, 'Ana')")
    # 2026-12-15 09:00 UTC = 819018000 s after the 2001 Apple epoch
    con.execute("INSERT INTO message VALUES (10, 'I will send it Friday',"
                " 819018000, 0, 2, 0)")
    # nanosecond timestamp (newer macOS), from me
    con.execute("INSERT INTO message VALUES (11, 'Thanks!',"
                " 819018000000000000, 1, 0, 0)")
    # no text -> excluded; item_type 1 (not a plain message) -> excluded
    con.execute("INSERT INTO message VALUES (12, NULL, 819018000, 0, 2, 0)")
    con.execute("INSERT INTO message VALUES (13, 'Tapback', 819018000, 0, 2, 1)")
    con.execute("INSERT INTO chat_message_join VALUES (1, 10)")
    con.execute("INSERT INTO chat_message_join VALUES (1, 11)")
    con.commit()
    con.close()


def test_apple_date_seconds_and_nanoseconds():
    assert _apple_date_to_iso(819018000).startswith("2026-12-15T09:00:00")
    assert _apple_date_to_iso(819018000000000000).startswith("2026-12-15T09:00:00")
    assert _apple_date_to_iso("junk") == ""


def test_imessage_refuses_cleanly_off_macos(tmp_path):
    conn = IMessageConnector(db_path=tmp_path / "chat.db")
    assert not conn.configured()
    with pytest.raises(ValueError, match="macOS only"):
        conn.fetch()


def test_imessage_fixture_db_read_only(tmp_path):
    db = tmp_path / "chat.db"
    _fixture_chat_db(db)
    conn = IMessageConnector(db_path=db, platform="darwin")
    assert conn.configured()
    items = conn.fetch()
    assert len(items) == 2
    by_id = {i.source_id: i for i in items}
    ana = by_id["imessage:10"]
    assert ana.kind is SourceKind.SLACK
    assert ana.sender == "ana@example.com"
    assert ana.body == "I will send it Friday"
    assert ana.received_at.startswith("2026-12-15T09:00:00")
    assert ana.thread == "Ana"
    mine = by_id["imessage:11"]
    assert mine.sender == "me"
    # Read-only: the file was not modified (no -wal/-shm side effects
    # from a write, and the rows are still exactly as created).
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM message").fetchone()[0] == 4
    con.close()


def test_imessage_missing_db_on_darwin_raises(tmp_path):
    with pytest.raises(ValueError, match="database not found"):
        IMessageConnector(db_path=tmp_path / "nope.db",
                          platform="darwin").fetch()


# ----------------------------------------------------------- Discord
DISCORD_MESSAGES = [
    {"id": "d1", "content": "I'll send it Friday",
     "timestamp": "2026-12-15T09:00:00Z",
     "author": {"username": "ana", "global_name": "Ana"}},
    {"id": "d2", "content": "ok", "timestamp": "2026-12-15T09:01:00Z",
     "author": {"username": "bo", "global_name": None}},
]


def test_discord_not_configured_raises():
    with pytest.raises(ValueError, match="Discord not configured"):
        DiscordConnector(token="", channels=[]).fetch()
    with pytest.raises(ValueError, match="Discord not configured"):
        DiscordConnector(token="tok", channels=[]).fetch()


def test_discord_fetch_returns_items():
    fake = FakeUrlopen([("/channels/chan1/messages", DISCORD_MESSAGES)])
    items = DiscordConnector(token="tok", channels=["chan1"],
                             urlopen=fake).fetch()
    assert len(items) == 2
    assert items[0].kind is SourceKind.SLACK
    assert items[0].source_id == "discord:chan1:d1"
    assert items[0].sender == "Ana"
    assert items[0].body == "I'll send it Friday"
    assert items[1].sender == "bo"  # falls back to username
    assert items[1].thread == "#chan1"


def test_discord_api_error_raises():
    fake = FakeUrlopen([("/channels/chan1/messages",
                         {"message": "401: Unauthorized"})])
    with pytest.raises(ValueError, match="Discord API error"):
        DiscordConnector(token="bad", channels=["chan1"],
                         urlopen=fake).fetch()


# ---------------------------------------------------- notes detection
GRANOLA_JSON = {"notes": [
    {"id": "not_abc123", "title": "Q4 planning",
     "created_at": "2026-12-15T09:00:00Z",
     "owner": {"name": "Denny"},
     "summary": {"type": "doc", "content": [
         {"type": "paragraph", "content": [
             {"type": "text", "text": "We agreed to ship Friday."}]},
         {"type": "bullet_list", "content": [
             {"type": "list_item", "content": [
                 {"type": "paragraph", "content": [
                     {"type": "text", "text": "Ana sends the deck"}]}]}]}]},
     "transcript": [
         {"speaker": {"name": "Ana", "source": "microphone"},
          "text": "I'll send the deck Friday", "start_time": 12.5},
         {"speaker": {"name": "Bo", "source": "speaker"},
          "text": "Sounds good", "start_time": 15.0}]},
]}

FIREFLIES_JSON = {"data": {"transcripts": [
    {"id": "ff1", "title": "Weekly sync", "date": "2026-12-15T09:00:00Z",
     "attendees": [{"name": "Ana", "email": "ana@x.com"}],
     "sentences": [
         {"speaker_name": "Ana", "text": "I'll send it Friday",
          "start_time": 10},
         {"speaker_name": "Bo", "text": "Thanks", "start_time": 20}],
     "summary": {"overview": "Weekly sync notes.",
                 "keywords": ["deck", "Friday"],
                 "action_items": ["Ana to send the deck by Friday"],
                 "outline": ["Intro", "Decisions"]}},
]}}

FATHOM_JSON = {"meetings": [
    {"recording_id": 123, "title": "Q4 planning",
     "created_at": "2026-12-15T09:00:00Z",
     "recorded_by": {"name": "Denny"},
     "calendar_invitees": [{"name": "Ana", "email": "ana@x.com"}],
     "default_summary": {"markdown_formatted":
                         "## Summary\nWe agreed to ship Friday."},
     "action_items": [{"description": "Ana sends the deck",
                       "assignee": "Ana", "completed": False}],
     "transcript": [
         {"speaker": "Ana", "text": "I'll send the deck Friday",
          "timestamp": "00:00:12"},
         {"speaker": "Bo", "text": "Sounds good", "timestamp": "00:00:15"}]},
]}


def test_detect_json_formats(tmp_path):
    assert detect_notes_format(
        _write(tmp_path, "g.json", json.dumps(GRANOLA_JSON))) == "granola"
    assert detect_notes_format(
        _write(tmp_path, "f.json", json.dumps(FIREFLIES_JSON))) == "fireflies"
    assert detect_notes_format(
        _write(tmp_path, "fa.json", json.dumps(FATHOM_JSON))) == "fathom"
    generic = {"sender": "Ana", "subject": "Hi", "body": "hello"}
    assert detect_notes_format(
        _write(tmp_path, "gen.json", json.dumps(generic))) is None


def test_detect_markdown_formats(tmp_path):
    granola_md = ("---\nid: not_xyz\ncreated_at: 2026-12-15\n"
                  "title: Q4 planning\n---\n# Q4 planning\n\nNotes here.\n")
    assert detect_notes_format(
        _write(tmp_path, "g.md", granola_md)) == "granola"
    fathom_md = ("# Q4 planning\n\n[View in Fathom]"
                 "(https://fathom.video/calls/123)\n\n## AI Summary\nShip Friday.\n")
    assert detect_notes_format(
        _write(tmp_path, "fa.md", fathom_md)) == "fathom"
    fireflies_md = ("# Weekly sync\n\nDownloaded from Fireflies.ai\n\n"
                    "Ana [00:01:00]: I'll send it Friday\n")
    assert detect_notes_format(
        _write(tmp_path, "f.md", fireflies_md)) == "fireflies"
    plain_md = "# Random notes\n\nJust some text.\n"
    assert detect_notes_format(
        _write(tmp_path, "p.md", plain_md)) is None


# ------------------------------------------------- Granola file parser
def test_parse_granola_json_flattens_prosemirror_and_transcript():
    items = parse_granola_export(GRANOLA_JSON)
    assert len(items) == 1
    item = items[0]
    assert item.kind is SourceKind.NOTES
    assert item.source_id == "granola:not_abc123"
    assert item.subject == "Q4 planning"
    assert item.sender == "Denny"
    assert "We agreed to ship Friday." in item.body
    assert "Ana sends the deck" in item.body
    assert "Ana [00:12]: I'll send the deck Friday" in item.body
    assert "Bo [00:15]: Sounds good" in item.body
    assert item.received_at == "2026-12-15T09:00:00Z"


def test_parse_granola_markdown_frontmatter_and_transcript(tmp_path):
    md = ("---\nid: not_xyz\ncreated_at: 2026-12-14\n"
          "title: Retro\n---\n# Retro\n\nWe agreed to ship Friday.\n\n"
          "## Transcript\n\nAna [00:01]: I'll send the deck Friday\n"
          "Bo: Sounds good\n")
    items = parse_granola_export(_write(tmp_path, "g.md", md))
    assert len(items) == 1
    assert items[0].source_id == "granola:not_xyz"
    assert items[0].subject == "Retro"
    assert "We agreed to ship Friday." in items[0].body
    assert "Ana [00:01]: I'll send the deck Friday" in items[0].body


# ----------------------------------------------- Fireflies file parser
def test_parse_fireflies_graphql_shape():
    items = parse_fireflies_export(FIREFLIES_JSON)
    assert len(items) == 1
    item = items[0]
    assert item.source_id == "fireflies:ff1"
    assert item.subject == "Weekly sync"
    assert item.sender == "Ana"
    assert "Weekly sync notes." in item.body
    assert "Ana [00:10]: I'll send it Friday" in item.body
    assert "Ana to send the deck by Friday" in item.body
    assert "Keywords: deck, Friday" in item.body


def test_parse_fireflies_download_json_variants():
    download = {"id": "ff9", "title": "Sync", "date": "2026-12-15",
                "transcript": [
                    {"speaker_name": "Ana", "text": "Send it Friday"},
                    {"speaker": "Bo", "text": "OK"}]}
    items = parse_fireflies_export(download)
    assert items[0].source_id == "fireflies:ff9"
    assert "Ana: Send it Friday" in items[0].body
    flat = {"id": "ff10", "title": "Sync2", "date": "2026-12-15",
            "transcript": "Ana [00:01:00]: Send it Friday\nBo: OK"}
    items = parse_fireflies_export(flat)
    assert "Ana [00:01:00]: Send it Friday" in items[0].body


def test_parse_fireflies_markdown(tmp_path):
    md = ("Weekly sync\n\nAna [00:01:00]: I'll send it Friday\n"
          "Bo [00:01:05]: Thanks\n")
    items = parse_fireflies_export(_write(tmp_path, "f.md", md))
    assert items[0].subject == "Weekly sync"
    assert "Ana [00:01:00]: I'll send it Friday" in items[0].body


# -------------------------------------------------- Fathom file parser
def test_parse_fathom_json_api_shape():
    items = parse_fathom_export(FATHOM_JSON)
    assert len(items) == 1
    item = items[0]
    assert item.source_id == "fathom:123"
    assert item.subject == "Q4 planning"
    assert item.sender == "Denny"
    assert "We agreed to ship Friday." in item.body
    assert "- [ ] Ana sends the deck (Ana)" in item.body
    assert "Ana [00:00:12]: I'll send the deck Friday" in item.body


def test_parse_fathom_markdown_sections(tmp_path):
    md = ("# Q4 planning\n\n## Meeting Details\n\n"
          "| Field | Value |\n| --- | --- |\n"
          "| Date | 2026-12-15 |\n| Duration | 30 min |\n\n"
          "## AI Summary\n\nWe agreed to ship Friday.\n\n"
          "## Action Items\n\n- Ana sends the deck\n- Bo reviews\n\n"
          "## Transcript\n\nAna [00:00:12]: I'll send the deck Friday\n"
          "Bo: Sounds good\n")
    items = parse_fathom_export(_write(tmp_path, "fa.md", md))
    assert len(items) == 1
    item = items[0]
    assert item.subject == "Q4 planning"
    assert item.received_at == "2026-12-15"
    assert "We agreed to ship Friday." in item.body
    assert "Ana sends the deck" in item.body
    assert "Ana [00:00:12]: I'll send the deck Friday" in item.body


# --------------------------------------------- dispatcher + ingest wire
def test_parse_notes_export_dispatch_and_rejection(tmp_path):
    granola = _write(tmp_path, "g.json", json.dumps(GRANOLA_JSON))
    assert parse_notes_export(granola)[0].source_id == "granola:not_abc123"
    generic = _write(tmp_path, "gen.md", "# Notes\n\nhello\n")
    with pytest.raises(ValueError, match="Not a Granola"):
        parse_notes_export(generic)


def test_import_notes_file_auto_detects_native_exports(tmp_path):
    granola = _write(tmp_path, "g.json", json.dumps(GRANOLA_JSON))
    assert import_notes_file(granola)[0].kind is SourceKind.NOTES
    fathom = _write(tmp_path, "fa.json", json.dumps(FATHOM_JSON))
    assert import_notes_file(fathom)[0].source_id == "fathom:123"
    # Generic files still go through the old importer unchanged.
    generic = _write(tmp_path, "gen.md", "## Standup\n\nAna: ship it\n")
    items = import_notes_file(generic)
    assert len(items) == 1 and items[0].subject == "Standup"


# ------------------------------------------------------ API connectors
def test_granola_api_connector_list_plus_detail():
    list_payload = {"notes": [{"id": "not_1", "title": "Q4",
                               "created_at": "2026-12-15",
                               "summary": "Short summary."}]}
    detail_payload = {"id": "not_1", "title": "Q4",
                      "created_at": "2026-12-15",
                      "summary": {"type": "doc", "content": [
                          {"type": "paragraph", "content": [
                              {"type": "text",
                               "text": "We agreed to ship Friday."}]}]},
                      "transcript": [
                          {"speaker": {"name": "Ana"}, "text": "Ship it"}]}
    fake = FakeUrlopen([("/notes?limit", list_payload),
                        ("/notes/not_1", detail_payload)])
    items = GranolaApiConnector(api_key="grn_x", urlopen=fake).fetch()
    assert len(items) == 1
    assert items[0].source_id == "granola:not_1"
    assert "We agreed to ship Friday." in items[0].body
    assert "Ana: Ship it" in items[0].body
    with pytest.raises(ValueError, match="Granola API not configured"):
        GranolaApiConnector(api_key="").fetch()


def test_fireflies_api_connector_graphql():
    fake = FakeUrlopen([("api.fireflies.ai", FIREFLIES_JSON)])
    items = FirefliesApiConnector(api_key="ff_key", urlopen=fake).fetch()
    assert len(items) == 1
    assert items[0].source_id == "fireflies:ff1"
    assert "Ana [00:10]: I'll send it Friday" in items[0].body
    with pytest.raises(ValueError, match="Fireflies API not configured"):
        FirefliesApiConnector(api_key="").fetch()


def test_fireflies_api_error_raises():
    fake = FakeUrlopen([("api.fireflies.ai",
                         {"errors": [{"message": "bad key"}]})])
    with pytest.raises(ValueError, match="Fireflies API error"):
        FirefliesApiConnector(api_key="bad", urlopen=fake).fetch()


def test_fathom_api_connector():
    fake = FakeUrlopen([("api.fathom.video", FATHOM_JSON)])
    items = FathomApiConnector(api_key="fathom_key", urlopen=fake).fetch()
    assert len(items) == 1
    assert items[0].source_id == "fathom:123"
    assert "Ana sends the deck" in items[0].body
    with pytest.raises(ValueError, match="Fathom API not configured"):
        FathomApiConnector(api_key="").fetch()


# ------------------------------------------------------------- ingest_all
class _StubConnector:
    def __init__(self, items):
        self._items = items

    def fetch(self):
        return self._items


def test_ingest_all_wires_new_connectors(monkeypatch):
    import keepword.ingest as ingest_mod
    from keepword.models import SourceItem
    canned = [SourceItem(kind=SourceKind.EMAIL, source_id="x",
                         subject="stub")]
    for name in ("OutlookMailConnector", "OutlookGraphMailConnector",
                 "TeamsConnector", "IMessageConnector", "DiscordConnector",
                 "GranolaApiConnector", "FirefliesApiConnector",
                 "FathomApiConnector"):
        monkeypatch.setattr(ingest_mod, name,
                            lambda *a, _i=canned, **k: _StubConnector(_i))
    items = ingest_all(outlook=True, outlook_graph=True, teams=True,
                       imessage=True, discord=True, granola=True,
                       fireflies=True, fathom=True)
    assert len(items) == 8
    assert all(i.source_id == "x" for i in items)


def test_ingest_all_default_empty():
    assert ingest_all() == []
