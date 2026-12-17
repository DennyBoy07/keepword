"""MCP server over stdio (JSON-RPC 2.0), in the shape of the Model
Context Protocol.

Bond's MCP is a remote server (https://app.askbond.ai/api/mcp) behind
sign-in; its exact tool list is NOT published, so Keepword's tools are
Keepword's own design from the observable behaviour (list/search to-dos,
ask, drafts, brief) — no Bond tool names are invented or claimed.

This server is local-first: no account, no OAuth, no credits. It exposes
the same store the CLI uses. Any MCP client that speaks stdio JSON-RPC
can connect to it.

Shared registry: ``TOOLS`` + ``MCPServer.handle`` are the ONE tool
registry for both transports. The HTTP transport (mcp_http.py) calls
the same ``handle`` — a tool added here appears on stdio and on HTTP
automatically, with no duplicated tool logic.
"""
from __future__ import annotations

import json
import sys
from typing import Optional

from .approval import ApprovalGate, draft_follow_up
from .brief import meeting_prep, morning_brief
from .models import TodoStatus, __version__
from .providers import get_provider
from .store import Store

SERVER_NAME = "keepword"
SERVER_VERSION = __version__  # single source of truth: keepword/models.py

TOOLS = [
    {
        "name": "list_todos",
        "description": "List to-dos in a view: active, monitoring, snoozed, history, or all.",
        "inputSchema": {
            "type": "object",
            "properties": {"view": {"type": "string", "default": "active"}},
        },
    },
    {
        "name": "get_todo",
        "description": "Get one to-do by id.",
        "inputSchema": {
            "type": "object",
            "properties": {"todo_id": {"type": "string"}},
            "required": ["todo_id"],
        },
    },
    {
        "name": "search_todos",
        "description": "Search to-dos by text (title, area, source, owner).",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "ask",
        "description": "Ask a question about your work across email, Slack, meetings and tasks.",
        "inputSchema": {
            "type": "object",
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
    },
    {
        "name": "add_todo",
        "description": "Add a to-do manually.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "due": {"type": "string", "description": "ISO date, optional"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "create_draft",
        "description": "Draft a follow-up message about a to-do. Drafts need human approval before anything is sent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "todo_id": {"type": "string"},
                "recipient": {"type": "string"},
            },
            "required": ["todo_id"],
        },
    },
    {
        "name": "approve_draft",
        "description": "Approve a pending draft so it may proceed.",
        "inputSchema": {
            "type": "object",
            "properties": {"draft_id": {"type": "string"}},
            "required": ["draft_id"],
        },
    },
    {
        "name": "send_draft",
        "description": "Send an APPROVED draft via the mock transport (default: records only, nothing actually sent) or the live transport. Refuses unless the draft is approved.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "draft_id": {"type": "string"},
                "transport": {"type": "string", "description": "'mock' (default) or 'live'"},
                "via": {"type": "string", "description": "'email' or 'slack' (overrides the draft's channel)"},
                "address": {"type": "string", "description": "email address or Slack channel (overrides the draft's address)"},
            },
            "required": ["draft_id"],
        },
    },
    {
        "name": "get_brief",
        "description": "Get the morning brief: what changed, what's blocked, what to do first.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "complete_todo",
        "description": "Mark a to-do done. Local state change only; undoable with the CLI 'undo' command.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "todo_id": {"type": "string"},
                "reason": {"type": "string", "description": "why it is done (shown in history)"},
            },
            "required": ["todo_id"],
        },
    },
    {
        "name": "snooze_todo",
        "description": "Snooze a to-do until an ISO date (default tomorrow). Undoable with the CLI 'undo' command.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "todo_id": {"type": "string"},
                "until": {"type": "string", "description": "ISO date, e.g. 2026-12-20"},
            },
            "required": ["todo_id"],
        },
    },
]


def _todo_summary(t) -> dict:
    return {
        "id": t.id, "title": t.title, "priority": t.priority.value,
        "status": t.status.value, "due": t.due, "due_label": t.due_label,
        "owner": t.owner, "owed_by": t.owed_by, "area": t.area,
        "source": t.source_ref, "reason": t.reason, "score": round(t.score, 1),
    }


class MCPServer:
    def __init__(self, store: Store, provider_name: str = "mock"):
        self.store = store
        self.provider = get_provider(provider_name)
        self.gate = ApprovalGate(store)

    # ------------------------------------------------------------ dispatch
    def handle(self, msg: dict) -> Optional[dict]:
        method = msg.get("method", "")
        req_id = msg.get("id")
        params = msg.get("params") or {}
        if method == "initialize":
            return self._result(req_id, {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            })
        if method in ("notifications/initialized", "notifications/cancelled"):
            return None
        if method == "ping":
            return self._result(req_id, {})
        if method == "tools/list":
            return self._result(req_id, {"tools": TOOLS})
        if method == "tools/call":
            return self._call_tool(req_id, params)
        if method == "resources/list":
            return self._result(req_id, {"resources": [
                {"uri": "keepword://todos", "name": "To-do list",
                 "mimeType": "application/json"},
                {"uri": "keepword://brief", "name": "Morning brief",
                 "mimeType": "text/plain"},
            ]})
        if method == "resources/read":
            uri = params.get("uri", "")
            if uri == "keepword://todos":
                text = json.dumps(
                    [_todo_summary(t) for t in self.store.list_todos("all")],
                    indent=2)
                return self._result(req_id, {"contents": [
                    {"uri": uri, "mimeType": "application/json", "text": text}]})
            if uri == "keepword://brief":
                return self._result(req_id, {"contents": [
                    {"uri": uri, "mimeType": "text/plain",
                     "text": morning_brief(self.store)}]})
            return self._error(req_id, -32602, f"Unknown resource: {uri}")
        return self._error(req_id, -32601, f"Method not found: {method}")

    def _call_tool(self, req_id, params: dict) -> dict:
        name = params.get("name", "")
        args = params.get("arguments") or {}
        try:
            if name == "list_todos":
                todos = self.store.list_todos(args.get("view", "active"))
                text = json.dumps([_todo_summary(t) for t in todos], indent=2)
            elif name == "get_todo":
                t = self.store.get_todo(args.get("todo_id", ""))
                text = json.dumps(_todo_summary(t), indent=2) if t else "Not found."
            elif name == "search_todos":
                todos = self.store.search_todos(args.get("query", ""))
                text = json.dumps([_todo_summary(t) for t in todos], indent=2)
            elif name == "ask":
                text = self._ask(args.get("question", ""))
            elif name == "add_todo":
                text = self._add_todo(args)
            elif name == "create_draft":
                text = self._create_draft(args)
            elif name == "approve_draft":
                draft = self.gate.approve(args.get("draft_id", ""))
                text = (f"Draft {draft.id} approved." if draft
                        else "Draft not found or not pending.")
            elif name == "send_draft":
                text = self._send_draft(args)
            elif name == "get_brief":
                text = morning_brief(self.store)
            elif name == "complete_todo":
                todo = self.store.get_todo(args.get("todo_id", ""))
                if todo is None:
                    text = "To-do not found."
                elif self.store.complete_todo(
                        args.get("todo_id", ""),
                        reason=args.get("reason", "") or "Marked done"):
                    text = f"Done: {todo.title}"
                else:
                    text = "Already done."
            elif name == "snooze_todo":
                from datetime import date as _date, timedelta as _td
                todo = self.store.get_todo(args.get("todo_id", ""))
                if todo is None:
                    text = "To-do not found."
                else:
                    until = args.get("until", "") or (
                        _date.today() + _td(days=1)).isoformat()
                    ok = self.store.snooze_todo(args.get("todo_id", ""), until)
                    text = (f"Snoozed: {todo.title} until {until}"
                            if ok else "Could not snooze.")
            else:
                return self._error(req_id, -32602, f"Unknown tool: {name}")
        except Exception as exc:  # noqa: BLE001 — surface as a tool error
            return self._error(req_id, -32603, f"Tool failed: {exc}")
        return self._result(req_id, {"content": [
            {"type": "text", "text": text}]})

    # ------------------------------------------------------------ tools
    def _ask(self, question: str) -> str:
        q = question.lower()
        if "forget" in q or "missing" in q or "what am i" in q:
            active = self.store.list_todos("active")
            if not active:
                return "Nothing on your list — nothing forgotten."
            lines = ["Things that may need you:"]
            for t in active[:5]:
                lines.append(f"- [{t.priority.value}] {t.title} (due {t.due or '—'})")
            return "\n".join(lines)
        if "who owes" in q or "waiting" in q:
            monitoring = self.store.list_todos("monitoring")
            owed = [t for t in self.store.list_todos("all") if t.owed_by]
            if not owed and not monitoring:
                return "Nobody owes you anything right now."
            lines = ["People who owe you something:"]
            for t in owed[:8]:
                lines.append(f"- {t.owed_by}: {t.title}")
            return "\n".join(lines)
        if "next" in q or "do first" in q or "what should" in q:
            active = self.store.list_todos("active")
            if not active:
                return "Your list is clear."
            t = active[0]
            return f"Do this first: [{t.priority.value}] {t.title} (due {t.due or '—'}). {t.reason}"
        # Fall back to the model provider with the list as context.
        active = self.store.list_todos("active")
        context = "\n".join(
            f"- [{t.priority.value}] {t.title} (due {t.due or '—'})"
            for t in active[:10]) or "The list is empty."
        return self.provider.complete(
            f"Question: {question}\n\nThe user's to-do list:\n{context}",
            system="You answer questions about the user's work from their to-do list. Be direct and short.",
        )

    def _add_todo(self, args: dict) -> str:
        from .extract import clean_task
        from .models import Todo, fingerprint
        title, _due = clean_task(args.get("title", ""))
        if not title:
            return "Title is required (at least two words)."
        todo = Todo(
            id="td_" + fingerprint(title, args.get("due", "")),
            title=title, due=args.get("due", "") or _due,
            source_ref="Added manually",
            reason="Added manually",
        )
        self.store.merge_todos([todo])
        self.store.save()
        return f"Added: [{todo.priority.value}] {todo.title}"

    def _create_draft(self, args: dict) -> str:
        todo = self.store.get_todo(args.get("todo_id", ""))
        if todo is None:
            return "To-do not found."
        subject, body = draft_follow_up(todo, provider=self.provider,
                                        recipient=args.get("recipient", ""))
        draft = self.gate.create_draft("follow_up_email", subject, body,
                                       target=args.get("recipient", ""),
                                       todo_id=todo.id)
        return (f"Draft created ({draft.id}) — pending approval, nothing sent:\n"
                f"Subject: {subject}\n{body}")

    def _send_draft(self, args: dict) -> str:
        """Send an approved draft. Defaults to the mock transport (records
        only); live only when the caller explicitly asks for it."""
        from .send import get_transport
        draft = self.store.drafts.get(args.get("draft_id", ""))
        if draft is None:
            return "Draft not found."
        if draft.status != "approved":
            return (f"Refused: draft {draft.id} is {draft.status} — only "
                    "approved drafts can send. Approve it first.")
        transport = get_transport(args.get("transport", "mock"))
        result = self.gate.send_approved(
            draft.id, transport,
            via=args.get("via", ""), address=args.get("address", ""))
        if result is None:
            return "Refused: draft is not approved."
        if result.get("ok"):
            return (f"Sent ({result.get('transport')} via "
                    f"{result.get('via')} to {result.get('to') or result.get('channel')}).")
        return f"Send failed: {result.get('detail', 'unknown error')}"

    # ------------------------------------------------------------ framing
    @staticmethod
    def _result(req_id, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": req_id,
                "error": {"code": code, "message": message}}


def run_stdio(store: Store, provider_name: str = "mock") -> None:
    """Serve MCP over stdio until stdin closes."""
    server = MCPServer(store, provider_name)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = server.handle(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
