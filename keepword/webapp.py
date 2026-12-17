"""Local web dashboard for Keepword — free, no framework, no account.

Bond has a web app; Keepword is CLI-only. This module is the free
local answer: a stdlib ``http.server`` dashboard that runs on the
user's own machine and shows the same list the CLI manages.

Free by default: everything here works out of the box with no key,
no account, no paid service. There is nothing in this module that
needs a bring-your-own-key slot — the dashboard reads the local store
and nothing else. (The remaining product-surface gap, a native Mac GUI
app / iMessage app, needs an Apple Developer account, which cannot be
a key slot — see the comparison doc, row 22.)

What it shows:
- Views Active / Monitoring / Snoozed / History with the counters
  (Surfaced / Done today / Cleaned / Monitoring / Snoozed).
- The morning brief, meeting prep (type a name), and promises.
- Drafts awaiting approval, with Approve / Deny buttons.

Safety — the approval gate is preserved:
- The buttons only call ``ApprovalGate.approve`` / ``deny``. They
  never send anything. Sending an approved draft still happens only
  through ``ApprovalGate.send_approved`` (CLI ``send``), so nothing
  leaves the machine from this dashboard.
- The server binds ``127.0.0.1`` by default: localhost only, never
  exposed on the network unless the user explicitly passes another
  host.

Public surface (the coordinator wires CLI commands later):
- ``build_dashboard_html(store, today=None, view="active", search="",
  prep_person="")`` — pure function, returns the dashboard HTML.
- ``make_server(store_path, host="127.0.0.1", port=8765)`` — returns
  the ``http.server`` instance without starting it (for tests).
- ``serve(store_path, host="127.0.0.1", port=8765)`` — blocks serving
  forever.
"""
from __future__ import annotations

import html
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

from .approval import ApprovalGate
from .brief import meeting_prep, morning_brief
from .prioritize import counters
from .store import Store

VIEWS = ("active", "monitoring", "snoozed", "history")
DEFAULT_PORT = 8765


# ------------------------------------------------------------------ html
def _esc(text: str) -> str:
    return html.escape(text or "", quote=True)


def _todo_rows(store: Store, view: str, search: str,
               today: Optional[date] = None) -> str:
    if search:
        items = store.search_todos(search, today)
        heading = f"Search results for “{_esc(search)}” ({len(items)})"
    else:
        items = store.list_todos(view, today)
        heading = f"{view.capitalize()} ({len(items)})"
    if not items:
        return f"<h2>{heading}</h2><p>Nothing here.</p>"
    rows = []
    for t in items:
        due = f" · due {t.due} ({t.due_label})" if t.due else ""
        owner = f" · {t.owed_by} owes it" if t.owed_by else ""
        rows.append(
            f"<li><b>[{t.priority.value}]</b> {_esc(t.title)}{due}{owner}"
            f"<br><small>{_esc(t.source_ref)}"
            f"{' — ' + _esc(t.reason) if t.reason else ''}</small></li>")
    return f"<h2>{heading}</h2><ul>{''.join(rows)}</ul>"


def _promise_rows(store: Store) -> str:
    open_promises = [p for p in store.promises.values() if not p.fulfilled]
    if not open_promises:
        return "<h2>Promises</h2><p>No open promises.</p>"
    rows = []
    for p in open_promises:
        who = p.promisor or "You"
        due = f" — due {p.due}" if p.due else ""
        rows.append(f"<li>{_esc(who)}: {_esc(p.text)}{due}</li>")
    return f"<h2>Promises ({len(open_promises)} open)</h2><ul>{''.join(rows)}</ul>"


def _draft_rows(store: Store) -> str:
    gate = ApprovalGate(store)
    pending = gate.pending()
    if not pending:
        return "<h2>Drafts awaiting approval</h2><p>None pending.</p>"
    rows = []
    for d in pending:
        rows.append(
            f"<li><b>{_esc(d.kind)}</b>: {_esc(d.title)}"
            f"<br><small>{_esc(d.body)}</small>"
            f"<br><form method='post' action='/approve/{_esc(d.id)}' "
            f"style='display:inline'>"
            f"<button type='submit'>Approve</button></form> "
            f"<form method='post' action='/deny/{_esc(d.id)}' "
            f"style='display:inline'>"
            f"<button type='submit'>Deny</button></form></li>")
    return (f"<h2>Drafts awaiting approval ({len(pending)})</h2>"
            f"<p>Nothing is sent from here — approving only marks the "
            f"draft approved; sending still needs the CLI approval gate.</p>"
            f"<ul>{''.join(rows)}</ul>")


def build_dashboard_html(store: Store, today: Optional[date] = None,
                         view: str = "active", search: str = "",
                         prep_person: str = "") -> str:
    """Pure function: the whole dashboard as one HTML string.

    ``view`` is one of active / monitoring / snoozed / history
    (anything else falls back to active). ``search`` filters the list
    by keyword; ``prep_person`` adds a meeting-prep section for that
    person. No network, no side effects — safe to call in tests."""
    today = today or date.today()
    if view not in VIEWS:
        view = "active"
    c = counters(list(store.todos.values()), today)
    brief = morning_brief(store, today)
    nav = " · ".join(
        f"<a href='/?view={v}'>{v.capitalize()}</a>" if v != view
        else f"<b>{v.capitalize()}</b>" for v in VIEWS)
    prep_section = ""
    if prep_person:
        prep_section = (
            f"<h2>Meeting prep — {_esc(prep_person)}</h2>"
            f"<pre>{_esc(meeting_prep(store, prep_person, today))}</pre>")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Keepword — dashboard</title>
<style>
body {{ font-family: system-ui, sans-serif; max-width: 800px;
       margin: 2em auto; padding: 0 1em; line-height: 1.5; }}
h1 {{ margin-bottom: 0; }} nav {{ margin: 0.5em 0 1em; }}
pre {{ background: #f4f4f4; padding: 1em; white-space: pre-wrap; }}
li {{ margin-bottom: 0.6em; }} button {{ margin-top: 0.3em; }}
small {{ color: #555; }}
</style></head><body>
<h1>Keepword</h1>
<p>Surfaced {c['surfaced']} · Done today {c['done_today']} · Cleaned {c['cleaned']}
 · Monitoring {c['monitoring']} · Snoozed {c['snoozed']}</p>
<nav>{nav}</nav>
<form method="get" action="/">
<input type="hidden" name="view" value="{view}">
<input type="search" name="q" value="{_esc(search)}" placeholder="Search to-dos…">
<button type="submit">Search</button></form>
<form method="get" action="/">
<input type="text" name="prep" value="{_esc(prep_person)}" placeholder="Meeting prep: person…">
<button type="submit">Prep</button></form>
<h2>Morning brief</h2>
<pre>{_esc(brief)}</pre>
{prep_section}
{_todo_rows(store, view, search, today)}
{_promise_rows(store)}
{_draft_rows(store)}
</body></html>"""


# ------------------------------------------------------------------ server
class _DashboardHandler(BaseHTTPRequestHandler):
    """Serves the dashboard; POSTs only approve/deny drafts.

    Every request reloads the store from disk, so changes made by the
    CLI (or another dashboard tab) show up immediately. The handler
    never sends anything externally and never deletes anything."""

    server_version = "KeepwordDashboard/0.5.0"

    @property
    def _store(self) -> Store:
        return Store(self.server.store_path)  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # keep test output quiet
        pass

    def _send_html(self, body: str, status: int = 200) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect_home(self, query: str) -> None:
        self.send_response(303)
        self.send_header("Location", "/?" + query)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path != "/":
            self._send_html("<h1>Not found</h1>", status=404)
            return
        params = parse_qs(parsed.query)
        view = params.get("view", ["active"])[0]
        search = params.get("q", [""])[0]
        prep = params.get("prep", [""])[0]
        self._send_html(build_dashboard_html(
            self._store, view=view, search=search, prep_person=prep))

    def do_POST(self):
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        # Only /approve/<draft_id> and /deny/<draft_id> exist. Anything
        # else is a 404 — there is no send/delete endpoint here.
        if len(parts) == 2 and parts[0] in ("approve", "deny"):
            store = self._store
            gate = ApprovalGate(store)
            draft_id = parts[1]
            if parts[0] == "approve":
                done = gate.approve(draft_id, by="web")
            else:
                done = gate.deny(draft_id, by="web")
            if done is None:
                self._send_html(
                    "<h1>Draft not found or already decided</h1>",
                    status=404)
                return
            self._redirect_home("view=active")
            return
        self._send_html("<h1>Not found</h1>", status=404)


def make_server(store_path: str | Path, host: str = "127.0.0.1",
                port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """Build the dashboard server without starting it (for tests)."""
    server = ThreadingHTTPServer((host, port), _DashboardHandler)
    server.store_path = Path(store_path)  # type: ignore[attr-defined]
    server.daemon_threads = True
    return server


def serve(store_path: str | Path, host: str = "127.0.0.1",
          port: int = DEFAULT_PORT) -> None:
    """Serve the dashboard forever. Binds localhost only by default.

    Pass an explicit ``host`` (e.g. ``"0.0.0.0"``) only if you
    understand you are exposing your to-do list on the local network.
    """
    server = make_server(store_path, host, port)
    print(f"Keepword dashboard at http://{host}:{server.server_address[1]}/ "
          f"(Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
