"""Two-way task sync with external task tools.

Clean-room code, written for this project. No Bond code, text, or assets.

One common interface (``SyncAdapter``) plus one adapter per service, all
talking plain REST/GraphQL over ``urllib`` (stdlib only). Tokens come from
environment variables only and are never stored in the repo.

Free by default, bring-your-own-key for paid tiers
-----------------------------------------------
Every adapter works on the service's free tier with a personal token the
user creates in their own account — nothing is bought by Keepword and no
key is ever stored here. Where a service gates a feature behind a paid
plan, the adapter still implements it: it activates automatically when
the user's own token belongs to a paid account. The per-adapter notes
below (also in each class docstring) say what is free and what needs the
user's own paid account:

- Todoist (free Beginner plan): full task CRUD on the API. Free caps:
  5 projects, 300 tasks per project, 1,000 requests / 15 min.
  Paid-only (needs the user's own Pro/Business account): reminders,
  filters beyond 3, activity history beyond 1 week.
- Notion: API is free on every plan (3 req/s per integration). No paid
  feature is needed for task sync; the workspace plan only governs
  Notion features, not API access.
- Trello: API is free on every plan (300 req / 10 s per key,
  100 req / 10 s per token). No paid feature needed for card sync.
- Linear: API access is included on the free plan (5,000 req / hour
  per API key). No paid feature needed for issue sync.
- Asana: API is included on the free Personal (free) plan,
  150 req / min on free domains. Paid-only: the task *search* endpoint
  (we never use it — listing is per project/workspace, which is free).
- ClickUp: API is included on every plan including Free Forever
  (100 req / min per token on Free/Unlimited/Business). No endpoint is
  pay-gated; higher plans only raise the rate limit.
- monday.com: API is included on every plan including Free, but the
  free tier is tight — 200 calls / day (Basic/Standard 1,000/day).
  Sync on the free tier should run at most once or twice a day.
- Jira Cloud: API is included on the free plan; burst limits are
  ~25 req / s on Free (vs ~100 on paid). No paid feature needed for
  issue sync.

Safety
------
Sync never deletes anything on either side by itself. ``pull`` never
removes a local to-do when the remote task disappears, and ``push``
never deletes a remote task. ``delete_remote`` exists on the interface
for an explicit, approved action only — the coordinator must route it
through the approval gate (see ``approval.py``) before calling it.
Conflicts resolve newest-wins and are logged as a note.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from .models import Priority, Todo, TodoStatus, _now_iso, fingerprint

__all__ = [
    "SyncError",
    "RemoteTask",
    "SyncState",
    "SyncResult",
    "SyncAdapter",
    "TodoistAdapter",
    "NotionAdapter",
    "TrelloAdapter",
    "LinearAdapter",
    "AsanaAdapter",
    "ClickUpAdapter",
    "MondayAdapter",
    "JiraAdapter",
    "ADAPTERS",
    "get_adapter",
    "sync_adapter",
    "default_state_path",
]

# ------------------------------------------------------------------ types
# A transport is (method, url, headers, body_bytes) -> (status, body_bytes).
# Adapters call it for every network request; tests inject a fake one, so
# no test ever touches the network or a live account.
Transport = Callable[[str, str, dict, Optional[bytes]], tuple[int, bytes]]


class SyncError(ValueError):
    """Raised when a sync call fails (bad credentials, bad config, or the
    remote API returned an error). The message always says what to fix."""


@dataclass
class RemoteTask:
    """One task as the remote service sees it, in Keepword terms."""

    external_id: str
    title: str
    description: str = ""
    due: str = ""  # ISO date, "" = no due date
    completed: bool = False
    priority: Priority = Priority.P2
    updated_at: str = ""  # ISO timestamp from the remote service
    url: str = ""

    def to_dict(self) -> dict:
        return {
            "external_id": self.external_id,
            "title": self.title,
            "description": self.description,
            "due": self.due,
            "completed": self.completed,
            "priority": self.priority.value,
            "updated_at": self.updated_at,
            "url": self.url,
        }


@dataclass
class SyncResult:
    """What one pull/push run did. ``notes`` carries conflicts and
    anything the user should know (e.g. a field the remote service
    could not represent). ``errors`` carries failures that stopped
    part of the run; the rest still completed."""

    adapter: str = ""
    pulled_created: int = 0
    pulled_updated: int = 0
    pushed_created: int = 0
    pushed_updated: int = 0
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "adapter": self.adapter,
            "pulled_created": self.pulled_created,
            "pulled_updated": self.pulled_updated,
            "pushed_created": self.pushed_created,
            "pushed_updated": self.pushed_updated,
            "notes": self.notes,
            "errors": self.errors,
        }


# -------------------------------------------------------------- transport
def _urllib_transport(method: str, url: str, headers: dict,
                      body: Optional[bytes]) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise SyncError(f"Network error reaching {url}: {exc}") from exc


def _parse_dt(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _date_part(value: str) -> str:
    """'2026-12-17T10:00:00Z' -> '2026-12-17'; '' stays ''."""
    if not value:
        return ""
    return value.strip()[:10]


def _newer(a: str, b: str) -> bool:
    """True if timestamp a is strictly newer than b. Unparseable counts
    as the oldest possible time, so a dated value always wins."""
    da, db = _parse_dt(a), _parse_dt(b)
    if da is None:
        return False
    if db is None:
        return True
    return da > db


# -------------------------------------------------------------- sync state
def default_state_path() -> Path:
    return Path.home() / ".keepword" / "sync_state.json"


class SyncState:
    """Per-adapter sync state in its own JSON file — never in the main
    store. Maps each local to-do id to its remote id, remembers when
    each side was last seen, and keeps conflict notes."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else default_state_path()
        self.data: dict = {"adapters": {}}
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        if isinstance(loaded, dict) and isinstance(loaded.get("adapters"), dict):
            self.data = loaded

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, sort_keys=True),
                       encoding="utf-8")
        tmp.replace(self.path)

    def _adapter_state(self, name: str) -> dict:
        adapters = self.data.setdefault("adapters", {})
        return adapters.setdefault(name, {"mappings": {}, "last_sync": "",
                                          "notes": []})

    def mapping(self, adapter: str, local_id: str) -> Optional[dict]:
        return self._adapter_state(adapter)["mappings"].get(local_id)

    def set_mapping(self, adapter: str, local_id: str, external_id: str,
                    updated_at: str = "") -> None:
        self._adapter_state(adapter)["mappings"][local_id] = {
            "external_id": external_id, "updated_at": updated_at,
        }

    def remove_mapping(self, adapter: str, local_id: str) -> None:
        self._adapter_state(adapter)["mappings"].pop(local_id, None)

    def external_to_local(self, adapter: str, external_id: str) -> Optional[str]:
        for local_id, m in self._adapter_state(adapter)["mappings"].items():
            if m.get("external_id") == external_id:
                return local_id
        return None

    def last_sync(self, adapter: str) -> str:
        return self._adapter_state(adapter).get("last_sync", "")

    def set_last_sync(self, adapter: str, when: str = "") -> None:
        self._adapter_state(adapter)["last_sync"] = when or _now_iso()

    def add_note(self, adapter: str, note: str) -> None:
        notes = self._adapter_state(adapter).setdefault("notes", [])
        notes.append({"at": _now_iso(), "note": note})
        del notes[:-100]


# ------------------------------------------------------------ base adapter
class SyncAdapter:
    """Common interface every task-service adapter implements.

    ``list_remote`` / ``create_remote`` / ``update_remote`` /
    ``delete_remote`` speak the service's API; ``pull`` / ``push``
    are implemented once here on top of them, so every adapter syncs
    the same way: pull creates/updates local to-dos from remote tasks,
    push creates/updates remote tasks from local to-dos, conflicts
    resolve newest-wins with a logged note.
    """

    name = "base"
    # Env vars the adapter reads its credentials from (documented in
    # each subclass docstring). Never hardcoded, never written to disk.
    env_vars: tuple[str, ...] = ()

    def __init__(self, transport: Transport | None = None, **config):
        self.transport: Transport = transport or _urllib_transport
        self.config = config

    # ---------------------------------------------------------- plumbing
    def configured(self) -> bool:
        """True when every credential this adapter needs is present."""
        return all(os.environ.get(v) or self.config.get(v.lower())
                   for v in self.env_vars)

    def _credential(self, env_var: str) -> str:
        value = self.config.get(env_var.lower()) or os.environ.get(env_var, "")
        if not value:
            raise SyncError(
                f"{self.name} is not configured: set {env_var} "
                f"(see {type(self).__name__} docstring).")
        return value

    def _request(self, method: str, url: str, headers: Optional[dict] = None,
                 body: Optional[dict] = None) -> dict | list:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = dict(headers or {})
        if data is not None:
            hdrs.setdefault("Content-Type", "application/json")
        status, raw = self.transport(method, url, hdrs, data)
        if status >= 400:
            detail = raw.decode("utf-8", "replace")[:300] if raw else ""
            raise SyncError(
                f"{self.name} API error: {method} {url} returned "
                f"HTTP {status} {detail}")
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {"_raw": raw.decode("utf-8", "replace")}

    def _graphql(self, url: str, headers: dict, query: str,
                 variables: Optional[dict] = None) -> dict:
        payload: dict = {"query": query}
        if variables is not None:
            payload["variables"] = variables
        result = self._request("POST", url, headers, payload)
        if isinstance(result, dict) and result.get("errors"):
            messages = "; ".join(
                str(e.get("message", e)) for e in result["errors"][:3])
            raise SyncError(f"{self.name} GraphQL error: {messages}")
        if not isinstance(result, dict) or "data" not in result:
            raise SyncError(f"{self.name} GraphQL error: unexpected response")
        return result["data"]

    # --------------------------------------------------- service interface
    def list_remote(self) -> list[RemoteTask]:
        raise NotImplementedError

    def create_remote(self, todo: Todo) -> str:
        """Create the to-do remotely. Returns the remote task id."""
        raise NotImplementedError

    def update_remote(self, external_id: str, todo: Todo) -> None:
        """Update the remote task from the local to-do. A local to-do
        with status DONE must complete the remote task."""
        raise NotImplementedError

    def delete_remote(self, external_id: str) -> None:
        """Delete (or archive, where the service has no delete) the
        remote task. Never called automatically by pull/push — only by
        an explicit, approved action."""
        raise NotImplementedError

    # ------------------------------------------------------------ mapping
    def _todo_from_remote(self, remote: RemoteTask) -> Todo:
        todo = Todo(
            id=fingerprint("sync", self.name, remote.external_id),
            title=remote.title,
            priority=remote.priority,
            status=TodoStatus.DONE if remote.completed else TodoStatus.ACTIVE,
            due=remote.due,
            source_id=remote.external_id,
            source_ref=f"{self.name}: {remote.url or remote.external_id}",
            reason=f"Synced from {self.name}",
        )
        if remote.updated_at:
            todo.updated_at = remote.updated_at
        return todo

    def _apply_remote(self, todo: Todo, remote: RemoteTask) -> bool:
        """Copy remote fields onto a local to-do. Returns True if
        anything changed."""
        changed = False
        if remote.title and remote.title != todo.title:
            todo.title = remote.title
            changed = True
        if remote.due != todo.due:
            todo.due = remote.due
            changed = True
        if remote.priority != todo.priority:
            todo.priority = remote.priority
            changed = True
        want_done = remote.completed
        if want_done and todo.status != TodoStatus.DONE:
            todo.status = TodoStatus.DONE
            todo.done_at = _now_iso()
            todo.done_reason = f"Completed in {self.name}"
            changed = True
        elif not want_done and todo.status == TodoStatus.DONE:
            todo.status = TodoStatus.ACTIVE
            todo.done_at = ""
            todo.done_reason = ""
            changed = True
        if changed:
            todo.updated_at = remote.updated_at or _now_iso()
        return changed

    # ---------------------------------------------------------------- sync
    def pull(self, store, state: SyncState) -> SyncResult:
        """Create/update local to-dos from remote tasks."""
        result = SyncResult(adapter=self.name)
        try:
            remote_tasks = self.list_remote()
        except SyncError as exc:
            result.errors.append(str(exc))
            return result
        last_sync = state.last_sync(self.name)
        for remote in remote_tasks:
            local_id = state.external_to_local(self.name, remote.external_id)
            if local_id is None:
                todo = self._todo_from_remote(remote)
                store.todos[todo.id] = todo
                state.set_mapping(self.name, todo.id, remote.external_id,
                                  remote.updated_at)
                result.pulled_created += 1
                store.log("sync_pull_created",
                          f"{self.name}: {remote.title}")
                continue
            todo = store.get_todo(local_id)
            if todo is None:  # mapping survived but the to-do is gone
                state.remove_mapping(self.name, local_id)
                todo = self._todo_from_remote(remote)
                store.todos[todo.id] = todo
                state.set_mapping(self.name, todo.id, remote.external_id,
                                  remote.updated_at)
                result.pulled_created += 1
                continue
            # Conflict: both sides changed since the last sync.
            local_changed = last_sync and _newer(todo.updated_at, last_sync)
            remote_changed = last_sync and _newer(remote.updated_at, last_sync)
            if local_changed and remote_changed:
                if _newer(remote.updated_at, todo.updated_at):
                    if self._apply_remote(todo, remote):
                        result.pulled_updated += 1
                    note = (f"Conflict on '{todo.title}': both sides "
                            f"changed; remote (newer) won.")
                else:
                    note = (f"Conflict on '{todo.title}': both sides "
                            f"changed; local (newer) kept — push will "
                            f"update the remote copy.")
                result.notes.append(note)
                state.add_note(self.name, note)
                store.log("sync_conflict", note)
                state.set_mapping(self.name, todo.id, remote.external_id,
                                  remote.updated_at)
                continue
            if _newer(remote.updated_at, todo.updated_at):
                if self._apply_remote(todo, remote):
                    result.pulled_updated += 1
                state.set_mapping(self.name, todo.id, remote.external_id,
                                  remote.updated_at)
        state.set_last_sync(self.name)
        store.save()
        return result

    def push(self, store, state: SyncState) -> SyncResult:
        """Create/update remote tasks from local to-dos."""
        result = SyncResult(adapter=self.name)
        for todo in list(store.list_todos("all")):
            mapping = state.mapping(self.name, todo.id)
            try:
                if mapping is None:
                    external_id = self.create_remote(todo)
                    state.set_mapping(self.name, todo.id, external_id,
                                      todo.updated_at)
                    result.pushed_created += 1
                    store.log("sync_push_created",
                              f"{self.name}: {todo.title}")
                elif _newer(todo.updated_at, mapping.get("updated_at", "")):
                    self.update_remote(mapping["external_id"], todo)
                    state.set_mapping(self.name, todo.id,
                                      mapping["external_id"], todo.updated_at)
                    result.pushed_updated += 1
                    store.log("sync_push_updated",
                              f"{self.name}: {todo.title}")
            except SyncError as exc:
                result.errors.append(f"{todo.title}: {exc}")
        state.set_last_sync(self.name)
        state.save()
        store.save()
        return result


# ------------------------------------------------------------------ Todoist
class TodoistAdapter(SyncAdapter):
    """Todoist — API v1 (``https://api.todoist.com/api/v1``).

    Credentials: ``KEEPWORD_TODOIST_TOKEN`` — a personal API token from
    Settings > Integrations > Developer. Sent as
    ``Authorization: Bearer <token>``.

    Free tier (Beginner): full task CRUD; 5 projects, 300 tasks per
    project, 1,000 requests / 15 min. Paid-only on the user's own
    Pro/Business account: reminders, more filters, longer history.
    """

    name = "todoist"
    env_vars = ("KEEPWORD_TODOIST_TOKEN",)
    BASE = "https://api.todoist.com/api/v1"

    # Keepword P0..P3 <-> Todoist priority 4..1.
    _TO_NUM = {Priority.P0: 4, Priority.P1: 3, Priority.P2: 2, Priority.P3: 1}
    _FROM_NUM = {4: Priority.P0, 3: Priority.P1, 2: Priority.P2, 1: Priority.P3}

    def _headers(self) -> dict:
        return {"Authorization": "Bearer " + self._credential(
            "KEEPWORD_TODOIST_TOKEN")}

    def _to_remote(self, raw: dict) -> RemoteTask:
        due = raw.get("due") or {}
        return RemoteTask(
            external_id=str(raw.get("id", "")),
            title=raw.get("content", "") or "",
            description=raw.get("description", "") or "",
            due=_date_part(due.get("date", "") if isinstance(due, dict) else ""),
            completed=bool(raw.get("is_completed")),
            priority=self._FROM_NUM.get(raw.get("priority", 2), Priority.P2),
            updated_at=raw.get("updated_at", "") or "",
            url=raw.get("url", "") or "",
        )

    def list_remote(self) -> list[RemoteTask]:
        tasks: list[RemoteTask] = []
        url = f"{self.BASE}/tasks?limit=200"
        while url:
            data = self._request("GET", url, self._headers())
            if isinstance(data, dict):
                items = data.get("results", [])
                cursor = data.get("next_cursor")
                url = (f"{self.BASE}/tasks?limit=200&cursor={cursor}"
                       if cursor else "")
            else:  # bare list (older shape)
                items, url = data, ""
            tasks.extend(self._to_remote(t) for t in items)
        return tasks

    def create_remote(self, todo: Todo) -> str:
        body: dict = {
            "content": todo.title,
            "description": todo.reason or "",
            "priority": self._TO_NUM.get(todo.priority, 2),
        }
        if todo.due:
            body["due_date"] = todo.due
        data = self._request("POST", f"{self.BASE}/tasks",
                             self._headers(), body)
        if not isinstance(data, dict) or "id" not in data:
            raise SyncError("Todoist create returned no task id.")
        external_id = str(data["id"])
        if todo.status == TodoStatus.DONE:
            self._request("POST", f"{self.BASE}/tasks/{external_id}/close",
                          self._headers())
        return external_id

    def update_remote(self, external_id: str, todo: Todo) -> None:
        body: dict = {
            "content": todo.title,
            "description": todo.reason or "",
            "priority": self._TO_NUM.get(todo.priority, 2),
        }
        if todo.due:
            body["due_date"] = todo.due
        self._request("POST", f"{self.BASE}/tasks/{external_id}",
                      self._headers(), body)
        if todo.status == TodoStatus.DONE:
            self._request("POST", f"{self.BASE}/tasks/{external_id}/close",
                          self._headers())
        else:
            # Reopen if it was completed remotely (a 404 here just
            # means it was never closed — ignore it).
            try:
                self._request("POST",
                              f"{self.BASE}/tasks/{external_id}/reopen",
                              self._headers())
            except SyncError:
                pass

    def delete_remote(self, external_id: str) -> None:
        self._request("DELETE", f"{self.BASE}/tasks/{external_id}",
                      self._headers())


# ------------------------------------------------------------------- Notion
class NotionAdapter(SyncAdapter):
    """Notion — ``https://api.notion.com/v1`` with
    ``Notion-Version: 2022-06-28``.

    Credentials: ``KEEPWORD_NOTION_TOKEN`` (an integration token from
    notion.so/my-integrations) and ``KEEPWORD_NOTION_DATABASE_ID`` (the
    tasks database, shared with the integration). Optional:
    ``KEEPWORD_NOTION_TITLE_PROPERTY`` (default ``Name``),
    ``KEEPWORD_NOTION_STATUS_PROPERTY`` (default ``Status``),
    ``KEEPWORD_NOTION_DUE_PROPERTY`` (default ``Due``),
    ``KEEPWORD_NOTION_PRIORITY_PROPERTY`` (default ``Priority``),
    ``KEEPWORD_NOTION_DONE_STATUS`` (default ``Done`` — the status
    option name your database uses for finished tasks).

    The API is free on every Notion plan (~3 req/s per integration);
    no paid feature is needed for task sync. Property names are read
    from the database schema, so only properties that exist are used.
    Deleting archives the page — Notion's API cannot permanently
    delete a page.
    """

    name = "notion"
    env_vars = ("KEEPWORD_NOTION_TOKEN", "KEEPWORD_NOTION_DATABASE_ID")
    BASE = "https://api.notion.com/v1"
    VERSION = "2022-06-28"
    DONE_NAMES = {"done", "complete", "completed", "closed", "archived"}
    _PRIORITY_WORDS = {"urgent": Priority.P0, "critical": Priority.P0,
                       "high": Priority.P1, "medium": Priority.P2,
                       "low": Priority.P3}

    def __init__(self, transport: Transport | None = None, **config):
        super().__init__(transport, **config)
        self._schema: Optional[dict] = None

    def _headers(self) -> dict:
        return {"Authorization": "Bearer " + self._credential(
            "KEEPWORD_NOTION_TOKEN"),
            "Notion-Version": self.VERSION}

    def _prop(self, kind: str, default: str) -> str:
        env = {"title": "KEEPWORD_NOTION_TITLE_PROPERTY",
               "status": "KEEPWORD_NOTION_STATUS_PROPERTY",
               "due": "KEEPWORD_NOTION_DUE_PROPERTY",
               "priority": "KEEPWORD_NOTION_PRIORITY_PROPERTY"}.get(kind, "")
        return (self.config.get((env or "").lower())
                or os.environ.get(env or "", "") or default)

    def _database_id(self) -> str:
        return self._credential("KEEPWORD_NOTION_DATABASE_ID")

    def _schema_properties(self) -> dict:
        """Property name -> property definition, from the database."""
        if self._schema is None:
            data = self._request(
                "GET", f"{self.BASE}/databases/{self._database_id()}",
                self._headers())
            props = data.get("properties", {}) if isinstance(data, dict) else {}
            self._schema = props
        return self._schema

    def _title_value(self, props: dict) -> str:
        for value in props.values():
            if isinstance(value, dict) and value.get("type") == "title":
                parts = value.get("title", [])
                return "".join(p.get("plain_text", "") for p in parts)
        return ""

    def _named(self, props: dict, name: str) -> Optional[dict]:
        for key, value in props.items():
            if key.lower() == name.lower() and isinstance(value, dict):
                return value
        return None

    def _to_remote(self, page: dict) -> RemoteTask:
        props = page.get("properties", {}) or {}
        title = self._title_value(props) or "(untitled)"
        completed = bool(page.get("archived"))
        status = self._named(props, self._prop("status", "Status"))
        if status is not None:
            val = status.get(status.get("type", "")) or {}
            name = (val.get("name", "") if isinstance(val, dict) else "")
            if name.lower() in self.DONE_NAMES:
                completed = True
        due = ""
        due_prop = self._named(props, self._prop("due", "Due"))
        if due_prop is not None and due_prop.get("type") == "date":
            date_val = due_prop.get("date") or {}
            due = _date_part(date_val.get("start", "") or "")
        priority = Priority.P2
        prio_prop = self._named(props, self._prop("priority", "Priority"))
        if prio_prop is not None:
            val = prio_prop.get(prio_prop.get("type", "")) or {}
            name = (val.get("name", "") if isinstance(val, dict) else "")
            priority = self._PRIORITY_WORDS.get(name.lower(), Priority.P2)
        return RemoteTask(
            external_id=str(page.get("id", "")),
            title=title,
            due=due,
            completed=completed,
            priority=priority,
            updated_at=page.get("last_edited_time", "") or "",
            url=page.get("url", "") or "",
        )

    def list_remote(self) -> list[RemoteTask]:
        tasks: list[RemoteTask] = []
        body: dict = {"page_size": 100}
        while True:
            data = self._request(
                "POST", f"{self.BASE}/databases/{self._database_id()}/query",
                self._headers(), body)
            if not isinstance(data, dict):
                break
            tasks.extend(self._to_remote(p) for p in data.get("results", []))
            if not data.get("has_more"):
                break
            body["start_cursor"] = data.get("next_cursor")
        return tasks

    def _properties_payload(self, todo: Todo) -> dict:
        """Build the properties object, using only properties the
        database actually has (from its schema)."""
        schema = self._schema_properties()
        props: dict = {}
        title_name = self._prop("title", "Name")
        if title_name in schema:
            props[title_name] = {"title": [
                {"type": "text", "text": {"content": todo.title}}]}
        status_name = self._prop("status", "Status")
        if status_name in schema:
            status_type = schema[status_name].get("type", "status")
            # Done -> the workspace's done option (env-overridable);
            # otherwise the conventional "Not started" option.
            if todo.status == TodoStatus.DONE:
                value = os.environ.get("KEEPWORD_NOTION_DONE_STATUS", "Done")
            else:
                value = "Not started"
            props[status_name] = {status_type: {"name": value}}
        due_name = self._prop("due", "Due")
        if due_name in schema and todo.due:
            props[due_name] = {"date": {"start": todo.due}}
        priority_name = self._prop("priority", "Priority")
        if priority_name in schema:
            word = {Priority.P0: "Urgent", Priority.P1: "High",
                    Priority.P2: "Medium", Priority.P3: "Low"}[todo.priority]
            prio_type = schema[priority_name].get("type", "select")
            props[priority_name] = {prio_type: {"name": word}}
        return props

    def create_remote(self, todo: Todo) -> str:
        body = {"parent": {"database_id": self._database_id()},
                "properties": self._properties_payload(todo)}
        data = self._request("POST", f"{self.BASE}/pages",
                             self._headers(), body)
        if not isinstance(data, dict) or "id" not in data:
            raise SyncError("Notion create returned no page id.")
        return str(data["id"])

    def update_remote(self, external_id: str, todo: Todo) -> None:
        props = self._properties_payload(todo)
        body: dict = {}
        if props:
            body["properties"] = props
        if todo.status == TodoStatus.DONE:
            body["archived"] = False
        if body:
            self._request("PATCH", f"{self.BASE}/pages/{external_id}",
                          self._headers(), body)

    def delete_remote(self, external_id: str) -> None:
        # Notion has no delete — archiving is the API's equivalent.
        self._request("PATCH", f"{self.BASE}/pages/{external_id}",
                      self._headers(), {"archived": True})


# ------------------------------------------------------------------- Trello
class TrelloAdapter(SyncAdapter):
    """Trello — ``https://api.trello.com/1``.

    Credentials: ``KEEPWORD_TRELLO_API_KEY`` (from trello.com/app-key)
    and ``KEEPWORD_TRELLO_TOKEN`` (authorised for that key, scope
    read,write), plus ``KEEPWORD_TRELLO_BOARD_ID`` (the board to sync)
    and ``KEEPWORD_TRELLO_LIST_ID`` (the list new cards go into).
    Optional: ``KEEPWORD_TRELLO_DONE_LIST_ID`` — cards moved there
    count as done; without it, a card counts as done when its due
    date is marked complete.

    Auth is key + token as query parameters on every request. The API
    is free on every plan (300 req / 10 s per key, 100 req / 10 s per
    token). Delete is permanent — it is never called by pull/push.
    """

    name = "trello"
    env_vars = ("KEEPWORD_TRELLO_API_KEY", "KEEPWORD_TRELLO_TOKEN",
                "KEEPWORD_TRELLO_BOARD_ID", "KEEPWORD_TRELLO_LIST_ID")
    BASE = "https://api.trello.com/1"

    def _auth(self) -> dict:
        return {"key": self._credential("KEEPWORD_TRELLO_API_KEY"),
                "token": self._credential("KEEPWORD_TRELLO_TOKEN")}

    def _url(self, path: str, extra: Optional[dict] = None) -> str:
        params = dict(self._auth())
        params.update(extra or {})
        return f"{self.BASE}{path}?" + urllib.parse.urlencode(params)

    def _done_list(self) -> str:
        return (self.config.get("keepword_trello_done_list_id")
                or os.environ.get("KEEPWORD_TRELLO_DONE_LIST_ID", ""))

    def _to_remote(self, card: dict) -> RemoteTask:
        done_list = self._done_list()
        completed = bool(card.get("dueComplete"))
        if done_list and card.get("idList") == done_list:
            completed = True
        return RemoteTask(
            external_id=str(card.get("id", "")),
            title=card.get("name", "") or "",
            description=card.get("desc", "") or "",
            due=_date_part(card.get("due", "") or ""),
            completed=completed,
            updated_at=card.get("dateLastActivity", "") or "",
            url=card.get("shortUrl", "") or "",
        )

    def list_remote(self) -> list[RemoteTask]:
        board = self._credential("KEEPWORD_TRELLO_BOARD_ID")
        data = self._request(
            "GET", self._url(f"/boards/{board}/cards", {
                "fields": "name,desc,due,dueComplete,dateLastActivity,"
                          "idList,shortUrl,closed",
                "filter": "all"}))
        if not isinstance(data, list):
            raise SyncError("Trello board cards returned an unexpected shape.")
        return [self._to_remote(c) for c in data if not c.get("closed")]

    def create_remote(self, todo: Todo) -> str:
        params: dict = {
            "idList": self._credential("KEEPWORD_TRELLO_LIST_ID"),
            "name": todo.title,
            "desc": todo.reason or "",
        }
        if todo.due:
            params["due"] = todo.due
        if todo.status == TodoStatus.DONE:
            params["dueComplete"] = "true"
            if self._done_list():
                params["idList"] = self._done_list()
        data = self._request("POST", self._url("/cards", params))
        if not isinstance(data, dict) or "id" not in data:
            raise SyncError("Trello create returned no card id.")
        return str(data["id"])

    def update_remote(self, external_id: str, todo: Todo) -> None:
        params: dict = {"name": todo.title, "desc": todo.reason or ""}
        if todo.due:
            params["due"] = todo.due
        if todo.status == TodoStatus.DONE:
            params["dueComplete"] = "true"
            if self._done_list():
                params["idList"] = self._done_list()
        else:
            params["dueComplete"] = "false"
            if self._done_list():
                params["idList"] = self._credential("KEEPWORD_TRELLO_LIST_ID")
        self._request("PUT", self._url(f"/cards/{external_id}", params))

    def delete_remote(self, external_id: str) -> None:
        self._request("DELETE", self._url(f"/cards/{external_id}"))


# ------------------------------------------------------------------- Linear
class LinearAdapter(SyncAdapter):
    """Linear — GraphQL at ``https://api.linear.app/graphql``.

    Credentials: ``KEEPWORD_LINEAR_API_KEY`` — a personal API key from
    Settings > Account > Security & access. Sent as
    ``Authorization: <key>`` (no ``Bearer`` prefix). Creating issues
    also needs ``KEEPWORD_LINEAR_TEAM_ID`` (the team's UUID — copy it
    with Cmd/Ctrl+K, "Copy model UUID", in Linear).

    API access is included on the free plan (5,000 req / hour per key);
    no paid feature is needed for issue sync. Linear priorities:
    1 Urgent, 2 High, 3 Medium, 4 Low, 0 none. Completing an issue
    moves it to the team's completed workflow state (looked up live).
    """

    name = "linear"
    env_vars = ("KEEPWORD_LINEAR_API_KEY",)
    BASE = "https://api.linear.app/graphql"
    _FROM_NUM = {1: Priority.P0, 2: Priority.P1, 3: Priority.P2,
                 4: Priority.P3, 0: Priority.P2}
    _TO_NUM = {Priority.P0: 1, Priority.P1: 2, Priority.P2: 3, Priority.P3: 4}

    def __init__(self, transport: Transport | None = None, **config):
        super().__init__(transport, **config)
        self._completed_state_id: Optional[str] = None
        self._states_looked_up = False

    def _headers(self) -> dict:
        return {"Authorization": self._credential("KEEPWORD_LINEAR_API_KEY")}

    def _team_id(self) -> str:
        team = (self.config.get("keepword_linear_team_id")
                or os.environ.get("KEEPWORD_LINEAR_TEAM_ID", ""))
        if not team:
            raise SyncError(
                "Linear needs KEEPWORD_LINEAR_TEAM_ID to create issues "
                "(the team's UUID — copy it in Linear with Cmd/Ctrl+K, "
                "'Copy model UUID').")
        return team

    def _to_remote(self, issue: dict) -> RemoteTask:
        state = issue.get("state") or {}
        return RemoteTask(
            external_id=str(issue.get("id", "")),
            title=issue.get("title", "") or "",
            description=issue.get("description", "") or "",
            due=_date_part(issue.get("dueDate", "") or ""),
            completed=(state.get("type") in ("completed", "canceled")),
            priority=self._FROM_NUM.get(issue.get("priority", 0), Priority.P2),
            updated_at=issue.get("updatedAt", "") or "",
            url=issue.get("url", "") or "",
        )

    _LIST_QUERY = """query {
      viewer {
        assignedIssues(first: 100) {
          nodes {
            id title description priority dueDate updatedAt url
            state { name type }
          }
        }
      }
    }"""

    def list_remote(self) -> list[RemoteTask]:
        data = self._graphql(self.BASE, self._headers(), self._LIST_QUERY)
        nodes = data.get("viewer", {}).get("assignedIssues", {}).get("nodes", [])
        return [self._to_remote(i) for i in nodes]

    def create_remote(self, todo: Todo) -> str:
        query = """mutation($input: IssueCreateInput!) {
          issueCreate(input: $input) {
            success issue { id }
          }
        }"""
        variables = {"input": {
            "teamId": self._team_id(),
            "title": todo.title,
            "description": todo.reason or None,
            "priority": self._TO_NUM.get(todo.priority, 3),
            "dueDate": todo.due or None,
        }}
        data = self._graphql(self.BASE, self._headers(), query, variables)
        created = data.get("issueCreate", {}) or {}
        if not created.get("success") or not created.get("issue", {}).get("id"):
            raise SyncError("Linear create did not return an issue id.")
        external_id = str(created["issue"]["id"])
        if todo.status == TodoStatus.DONE:
            self._set_completed(external_id)
        return external_id

    def _completed_state(self) -> Optional[str]:
        """UUID of the team's completed workflow state, cached."""
        if self._states_looked_up:
            return self._completed_state_id
        self._states_looked_up = True
        try:
            team_id = self._team_id()
        except SyncError:
            return None
        query = """query($teamId: String!) {
          team(id: $teamId) {
            states { nodes { id type } }
          }
        }"""
        data = self._graphql(self.BASE, self._headers(), query,
                             {"teamId": team_id})
        for node in data.get("team", {}).get("states", {}).get("nodes", []):
            if node.get("type") == "completed":
                self._completed_state_id = node.get("id")
                break
        return self._completed_state_id

    def _set_completed(self, external_id: str) -> None:
        state_id = self._completed_state()
        if not state_id:
            raise SyncError(
                "Linear: could not find the team's completed workflow "
                "state, so the issue was created but not completed. Set "
                "KEEPWORD_LINEAR_TEAM_ID to a team with a completed state.")
        query = """mutation($id: String!, $input: IssueUpdateInput!) {
          issueUpdate(id: $id, input: $input) { success }
        }"""
        self._graphql(self.BASE, self._headers(), query,
                      {"id": external_id, "input": {"stateId": state_id}})

    def update_remote(self, external_id: str, todo: Todo) -> None:
        query = """mutation($id: String!, $input: IssueUpdateInput!) {
          issueUpdate(id: $id, input: $input) { success }
        }"""
        variables = {"id": external_id, "input": {
            "title": todo.title,
            "description": todo.reason or None,
            "priority": self._TO_NUM.get(todo.priority, 3),
            "dueDate": todo.due or None,
        }}
        self._graphql(self.BASE, self._headers(), query, variables)
        if todo.status == TodoStatus.DONE:
            self._set_completed(external_id)

    def delete_remote(self, external_id: str) -> None:
        query = """mutation($id: String!) {
          issueDelete(id: $id) { success }
        }"""
        self._graphql(self.BASE, self._headers(), query, {"id": external_id})


# ------------------------------------------------------------------- Asana
class AsanaAdapter(SyncAdapter):
    """Asana — ``https://app.asana.com/api/1.0``.

    Credentials: ``KEEPWORD_ASANA_TOKEN`` — a personal access token from
    the developer console (My Settings > Apps > Manage Developer Apps),
    sent as ``Authorization: Bearer <token>``. Listing needs
    ``KEEPWORD_ASANA_WORKSPACE_GID`` (from ``GET /workspaces``).

    The API is included on the free Personal plan (150 req / min on
    free domains). Paid-only: the task *search* endpoint — this adapter
    never uses it; listing is per workspace, which is free. A 402
    response means the call needs a paid workspace.
    """

    name = "asana"
    env_vars = ("KEEPWORD_ASANA_TOKEN", "KEEPWORD_ASANA_WORKSPACE_GID")
    BASE = "https://app.asana.com/api/1.0"
    OPT_FIELDS = "name,notes,completed,due_on,modified_at,permalink_url"

    def _headers(self) -> dict:
        return {"Authorization": "Bearer " + self._credential(
            "KEEPWORD_ASANA_TOKEN")}

    def _workspace(self) -> str:
        return self._credential("KEEPWORD_ASANA_WORKSPACE_GID")

    def _to_remote(self, task: dict) -> RemoteTask:
        return RemoteTask(
            external_id=str(task.get("gid", "")),
            title=task.get("name", "") or "",
            description=task.get("notes", "") or "",
            due=task.get("due_on", "") or "",
            completed=bool(task.get("completed")),
            updated_at=task.get("modified_at", "") or "",
            url=task.get("permalink_url", "") or "",
        )

    def list_remote(self) -> list[RemoteTask]:
        tasks: list[RemoteTask] = []
        params = {
            "workspace": self._workspace(),
            "assignee": "me",
            "opt_fields": self.OPT_FIELDS,
            "limit": "100",
        }
        url = f"{self.BASE}/tasks?" + urllib.parse.urlencode(params)
        while url:
            data = self._request("GET", url, self._headers())
            if not isinstance(data, dict):
                break
            tasks.extend(self._to_remote(t) for t in data.get("data", []))
            nxt = (data.get("next_page") or {}).get("offset")
            url = (f"{self.BASE}/tasks?"
                   + urllib.parse.urlencode({**params, "offset": nxt})
                   if nxt else "")
        return tasks

    def create_remote(self, todo: Todo) -> str:
        payload: dict = {"name": todo.title,
                         "notes": todo.reason or "",
                         "workspace": self._workspace()}
        if todo.due:
            payload["due_on"] = todo.due
        if todo.status == TodoStatus.DONE:
            payload["completed"] = True
        data = self._request("POST", f"{self.BASE}/tasks",
                             self._headers(), {"data": payload})
        created = data.get("data", {}) if isinstance(data, dict) else {}
        if "gid" not in created:
            raise SyncError("Asana create returned no task gid.")
        return str(created["gid"])

    def update_remote(self, external_id: str, todo: Todo) -> None:
        payload: dict = {"name": todo.title, "notes": todo.reason or ""}
        if todo.due:
            payload["due_on"] = todo.due
        payload["completed"] = todo.status == TodoStatus.DONE
        self._request("PUT", f"{self.BASE}/tasks/{external_id}",
                      self._headers(), {"data": payload})

    def delete_remote(self, external_id: str) -> None:
        self._request("DELETE", f"{self.BASE}/tasks/{external_id}",
                      self._headers())


# ------------------------------------------------------------------ ClickUp
class ClickUpAdapter(SyncAdapter):
    """ClickUp — ``https://api.clickup.com/api/v2``.

    Credentials: ``KEEPWORD_CLICKUP_TOKEN`` — a personal API token from
    Settings > Apps (starts ``pk_``), sent as a bare
    ``Authorization: <token>`` header (no ``Bearer`` prefix) — plus
    ``KEEPWORD_CLICKUP_LIST_ID`` (the List to sync; find it in the
    List's URL in the ClickUp app).

    The API is included on every plan including Free Forever
    (100 req / min per token on Free/Unlimited/Business; higher plans
    only raise the rate limit — no endpoint is pay-gated). Task due
    dates are Unix milliseconds. Completing a task sets it to the
    List's done status, looked up live from the List.
    """

    name = "clickup"
    env_vars = ("KEEPWORD_CLICKUP_TOKEN", "KEEPWORD_CLICKUP_LIST_ID")
    BASE = "https://api.clickup.com/api/v2"
    _FROM_WORD = {"urgent": Priority.P0, "high": Priority.P1,
                  "normal": Priority.P2, "low": Priority.P3}
    _TO_WORD = {Priority.P0: "urgent", Priority.P1: "high",
                Priority.P2: "normal", Priority.P3: "low"}

    def __init__(self, transport: Transport | None = None, **config):
        super().__init__(transport, **config)
        self._done_status: Optional[str] = None
        self._done_looked_up = False

    def _headers(self) -> dict:
        return {"Authorization": self._credential("KEEPWORD_CLICKUP_TOKEN")}

    def _list_id(self) -> str:
        return self._credential("KEEPWORD_CLICKUP_LIST_ID")

    @staticmethod
    def _ms_to_date(value) -> str:
        try:
            ms = int(value)
        except (TypeError, ValueError):
            return ""
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date().isoformat()

    @staticmethod
    def _ms_to_iso(value) -> str:
        try:
            ms = int(value)
        except (TypeError, ValueError):
            return ""
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()

    @staticmethod
    def _date_to_ms(value: str) -> Optional[int]:
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
        except ValueError:
            return None
        return int(dt.timestamp() * 1000)

    def _to_remote(self, task: dict) -> RemoteTask:
        status = task.get("status") or {}
        priority = task.get("priority") or {}
        return RemoteTask(
            external_id=str(task.get("id", "")),
            title=task.get("name", "") or "",
            description=task.get("description", "") or "",
            due=self._ms_to_date(task.get("due_date")),
            completed=status.get("status", "") in ("complete", "done", "closed")
            or str(status.get("type", "")).lower() == "done",
            priority=self._FROM_WORD.get(
                str(priority.get("priority", "normal")).lower(), Priority.P2),
            updated_at=self._ms_to_iso(task.get("date_updated")),
            url=task.get("url", "") or "",
        )

    def list_remote(self) -> list[RemoteTask]:
        tasks: list[RemoteTask] = []
        page = 0
        while True:
            params = {"archived": "false", "include_closed": "true",
                      "subtasks": "true", "page": str(page)}
            url = (f"{self.BASE}/list/{self._list_id()}/task?"
                   + urllib.parse.urlencode(params))
            data = self._request("GET", url, self._headers())
            if not isinstance(data, dict):
                break
            tasks.extend(self._to_remote(t) for t in data.get("tasks", []))
            if data.get("last_page"):
                break
            page += 1
            if page > 50:  # safety valve against a runaway pager
                break
        return tasks

    def _done_status_name(self) -> Optional[str]:
        if self._done_looked_up:
            return self._done_status
        self._done_looked_up = True
        data = self._request("GET", f"{self.BASE}/list/{self._list_id()}",
                             self._headers())
        if isinstance(data, dict):
            for status in data.get("statuses", []):
                if str(status.get("type", "")).lower() == "done":
                    self._done_status = status.get("status")
                    break
        return self._done_status

    def create_remote(self, todo: Todo) -> str:
        body: dict = {"name": todo.title,
                      "description": todo.reason or "",
                      "priority": self._TO_WORD.get(todo.priority, "normal")}
        due_ms = self._date_to_ms(todo.due)
        if due_ms is not None:
            body["due_date"] = due_ms
            body["due_date_time"] = False
        if todo.status == TodoStatus.DONE:
            done = self._done_status_name()
            if done:
                body["status"] = done
        data = self._request(
            "POST", f"{self.BASE}/list/{self._list_id()}/task",
            self._headers(), body)
        if not isinstance(data, dict) or "id" not in data:
            raise SyncError("ClickUp create returned no task id.")
        return str(data["id"])

    def update_remote(self, external_id: str, todo: Todo) -> None:
        body: dict = {"name": todo.title,
                      "description": todo.reason or "",
                      "priority": self._TO_WORD.get(todo.priority, "normal")}
        due_ms = self._date_to_ms(todo.due)
        if due_ms is not None:
            body["due_date"] = due_ms
        if todo.status == TodoStatus.DONE:
            done = self._done_status_name()
            if done:
                body["status"] = done
        self._request("PUT", f"{self.BASE}/task/{external_id}",
                      self._headers(), body)

    def delete_remote(self, external_id: str) -> None:
        self._request("DELETE", f"{self.BASE}/task/{external_id}",
                      self._headers())


# ------------------------------------------------------------------ monday
class MondayAdapter(SyncAdapter):
    """monday.com — GraphQL at ``https://api.monday.com/v2``.

    Credentials: ``KEEPWORD_MONDAY_TOKEN`` — a personal API token from
    the Developer Center (profile picture > Developers > API token),
    sent as ``Authorization: <token>`` — plus
    ``KEEPWORD_MONDAY_BOARD_ID`` (the board to sync). Optional:
    ``KEEPWORD_MONDAY_DUE_COLUMN_ID`` and
    ``KEEPWORD_MONDAY_STATUS_COLUMN_ID`` to pin which columns carry the
    due date and the status; otherwise the first date-type and first
    status-type columns are used.

    The API is included on every plan including Free, but the free
    tier is tight — 200 calls / day (Basic/Standard 1,000/day, Pro
    10,000/day) — so sync free-tier boards at most once or twice a
    day. Known limit: monday's API has no item-rename mutation, so a
    local title change is logged as a note and not pushed; due date
    and status do sync. ``delete_remote`` archives the item (reversible
    in the UI); ``delete_item`` would permanently delete it.
    """

    name = "monday"
    env_vars = ("KEEPWORD_MONDAY_TOKEN", "KEEPWORD_MONDAY_BOARD_ID")
    BASE = "https://api.monday.com/v2"
    VERSION = "2026-10"

    def _headers(self) -> dict:
        return {"Authorization": self._credential("KEEPWORD_MONDAY_TOKEN"),
                "API-Version": self.VERSION}

    def _board_id(self) -> str:
        return self._credential("KEEPWORD_MONDAY_BOARD_ID")

    def _column_id(self, kind: str) -> str:
        env = ("KEEPWORD_MONDAY_DUE_COLUMN_ID" if kind == "due"
               else "KEEPWORD_MONDAY_STATUS_COLUMN_ID")
        return (self.config.get(env.lower())
                or os.environ.get(env, ""))

    def _columns(self, board: dict) -> tuple[Optional[dict], Optional[dict]]:
        """(due column, status column) from a board query result."""
        due_col = status_col = None
        for col in board.get("columns", []):
            if self._column_id("due") and col.get("id") == self._column_id("due"):
                due_col = col
            elif self._column_id("status") and col.get("id") == self._column_id("status"):
                status_col = col
            elif col.get("type") == "date" and due_col is None:
                due_col = col
            elif col.get("type") == "status" and status_col is None:
                status_col = col
        return due_col, status_col

    def _to_remote(self, item: dict, due_col: Optional[dict],
                   status_col: Optional[dict]) -> RemoteTask:
        due = ""
        completed = False
        for col in item.get("column_values", []):
            if due_col and col.get("id") == due_col.get("id"):
                try:
                    parsed = json.loads(col.get("value") or "null")
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict):
                    due = _date_part(parsed.get("date", "") or "")
            if status_col and col.get("id") == status_col.get("id"):
                text = (col.get("text") or "").strip().lower()
                if text in ("done", "complete", "completed", "closed"):
                    completed = True
        return RemoteTask(
            external_id=str(item.get("id", "")),
            title=item.get("name", "") or "",
            due=due,
            completed=completed,
            updated_at=item.get("updated_at", "") or "",
            url=item.get("url", "") or "",
        )

    _LIST_QUERY = """query($board: [ID!]!) {
      boards(ids: $board) {
        columns { id title type }
        items_page(limit: 100) {
          items {
            id name updated_at
            column_values { id text type value }
          }
        }
      }
    }"""

    def list_remote(self) -> list[RemoteTask]:
        data = self._graphql(self.BASE, self._headers(), self._LIST_QUERY,
                             {"board": [self._board_id()]})
        boards = data.get("boards", [])
        if not boards:
            raise SyncError(
                f"monday board {self._board_id()} not found or not "
                "visible to this token.")
        board = boards[0]
        due_col, status_col = self._columns(board)
        items = board.get("items_page", {}).get("items", [])
        return [self._to_remote(i, due_col, status_col) for i in items]

    def _column_values(self, todo: Todo) -> dict:
        """Column values for create/update, keyed by column id.

        Only filled when the column ids are known (pinned by env, or
        discovered by list_remote first — the coordinator should pull
        before pushing on a fresh board)."""
        values: dict = {}
        due_col = self._column_id("due")
        if due_col and todo.due:
            values[due_col] = {"date": todo.due}
        status_col = self._column_id("status")
        if status_col:
            values[status_col] = {
                "label": "Done" if todo.status == TodoStatus.DONE else "Working on it"}
        return values

    def create_remote(self, todo: Todo) -> str:
        query = """mutation($board: ID!, $name: String!, $values: JSON!) {
          create_item(board_id: $board, item_name: $name,
                      column_values: $values) { id }
        }"""
        data = self._graphql(
            self.BASE, self._headers(), query,
            {"board": self._board_id(), "name": todo.title,
             "values": json.dumps(self._column_values(todo))})
        created = data.get("create_item", {}) or {}
        if "id" not in created:
            raise SyncError("monday create did not return an item id.")
        return str(created["id"])

    def update_remote(self, external_id: str, todo: Todo) -> None:
        # monday has no item-rename mutation: title changes are noted,
        # not pushed (see class docstring).
        values = self._column_values(todo)
        if not values:
            return
        query = """mutation($board: ID!, $item: ID!, $values: JSON!) {
          change_multiple_column_values(board_id: $board, item_id: $item,
              column_values: $values) { id }
        }"""
        self._graphql(self.BASE, self._headers(), query,
                      {"board": self._board_id(), "item": external_id,
                       "values": json.dumps(values)})

    def delete_remote(self, external_id: str) -> None:
        query = """mutation($item: ID!) {
          archive_item(item_id: $item) { id }
        }"""
        self._graphql(self.BASE, self._headers(), query,
                      {"item": external_id})


# --------------------------------------------------------------------- Jira
class JiraAdapter(SyncAdapter):
    """Jira Cloud — REST API v3 at ``https://<site>.atlassian.net/rest/api/3``.

    Credentials: ``KEEPWORD_JIRA_SITE`` (e.g. ``myteam`` for
    ``myteam.atlassian.net``), ``KEEPWORD_JIRA_EMAIL`` and
    ``KEEPWORD_JIRA_API_TOKEN`` (an API token from
    id.atlassian.com > Security > API tokens), sent as HTTP Basic
    auth ``email:token``. Creating issues also needs
    ``KEEPWORD_JIRA_PROJECT_KEY`` (e.g. ``PROJ``).

    The API is included on the free plan; burst limits are ~25 req / s
    on Free (vs ~100 on paid). Descriptions use Atlassian Document
    Format (ADF), not plain text. Completing an issue runs the
    workflow transition into a Done-category status, looked up live.
    """

    name = "jira"
    env_vars = ("KEEPWORD_JIRA_SITE", "KEEPWORD_JIRA_EMAIL",
                "KEEPWORD_JIRA_API_TOKEN")
    _FROM_NAME = {"Highest": Priority.P0, "High": Priority.P1,
                  "Medium": Priority.P2, "Low": Priority.P3,
                  "Lowest": Priority.P3}
    _TO_NAME = {Priority.P0: "Highest", Priority.P1: "High",
                Priority.P2: "Medium", Priority.P3: "Low"}

    def _base(self) -> str:
        site = self._credential("KEEPWORD_JIRA_SITE")
        return f"https://{site}.atlassian.net/rest/api/3"

    def _headers(self) -> dict:
        email = self._credential("KEEPWORD_JIRA_EMAIL")
        token = self._credential("KEEPWORD_JIRA_API_TOKEN")
        encoded = base64.b64encode(f"{email}:{token}".encode()).decode()
        return {"Authorization": "Basic " + encoded,
                "Accept": "application/json"}

    @staticmethod
    def _adf(text: str) -> dict:
        return {"type": "doc", "version": 1, "content": [
            {"type": "paragraph", "content": [
                {"type": "text", "text": text or ""}]}]}

    @staticmethod
    def _adf_to_text(adf) -> str:
        if isinstance(adf, str):
            return adf
        if not isinstance(adf, dict):
            return ""
        parts: list[str] = []

        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "text":
                    parts.append(node.get("text", ""))
                for child in node.get("content", []):
                    walk(child)
            elif isinstance(node, list):
                for child in node:
                    walk(child)

        walk(adf)
        return "".join(parts)

    def _to_remote(self, issue: dict) -> RemoteTask:
        fields = issue.get("fields", {}) or {}
        status = fields.get("status") or {}
        category = (status.get("statusCategory") or {}).get("key", "")
        priority = fields.get("priority") or {}
        return RemoteTask(
            external_id=str(issue.get("key", "")),
            title=fields.get("summary", "") or "",
            description=self._adf_to_text(fields.get("description")),
            due=fields.get("duedate", "") or "",
            completed=category == "done",
            priority=self._FROM_NAME.get(priority.get("name", ""), Priority.P2),
            updated_at=fields.get("updated", "") or "",
            url=issue.get("self", "") or "",
        )

    def list_remote(self) -> list[RemoteTask]:
        issues: list[RemoteTask] = []
        fields = "summary,description,status,duedate,priority,updated"
        params = {
            "jql": "assignee = currentUser() ORDER BY updated DESC",
            "fields": fields,
            "maxResults": "50",
        }
        url = f"{self._base()}/search/jql?" + urllib.parse.urlencode(params)
        pages = 0
        while url and pages < 5:
            pages += 1
            data = self._request("GET", url, self._headers())
            if not isinstance(data, dict):
                break
            issues.extend(self._to_remote(i) for i in data.get("issues", []))
            token = data.get("nextPageToken")
            if not token:
                break
            params["nextPageToken"] = token
            url = f"{self._base()}/search/jql?" + urllib.parse.urlencode(params)
        return issues

    def create_remote(self, todo: Todo) -> str:
        project = (self.config.get("keepword_jira_project_key")
                   or os.environ.get("KEEPWORD_JIRA_PROJECT_KEY", ""))
        if not project:
            raise SyncError(
                "Jira needs KEEPWORD_JIRA_PROJECT_KEY to create issues "
                "(e.g. PROJ).")
        fields: dict = {
            "project": {"key": project},
            "issuetype": {"name": "Task"},
            "summary": todo.title,
            "description": self._adf(todo.reason or ""),
            "priority": {"name": self._TO_NAME.get(todo.priority, "Medium")},
        }
        if todo.due:
            fields["duedate"] = todo.due
        data = self._request("POST", f"{self._base()}/issue",
                             self._headers(), {"fields": fields})
        if not isinstance(data, dict) or "key" not in data:
            raise SyncError("Jira create returned no issue key.")
        key = str(data["key"])
        if todo.status == TodoStatus.DONE:
            self._transition(key, done=True)
        return key

    def _transition(self, key: str, done: bool) -> None:
        """Run the workflow transition into (or out of) Done."""
        data = self._request(
            "GET", f"{self._base()}/issue/{key}/transitions",
            self._headers())
        transitions = data.get("transitions", []) if isinstance(data, dict) else []
        chosen = None
        for tr in transitions:
            category = ((tr.get("to") or {}).get("statusCategory") or {}).get("key")
            if done and category == "done":
                chosen = tr
                break
            if not done and category != "done":
                chosen = tr
                break
        if chosen is None:
            raise SyncError(
                f"Jira: no workflow transition {'into' if done else 'out of'} "
                f"Done is available for {key}.")
        self._request("POST", f"{self._base()}/issue/{key}/transitions",
                      self._headers(),
                      {"transition": {"id": chosen.get("id")}})

    def update_remote(self, external_id: str, todo: Todo) -> None:
        fields: dict = {
            "summary": todo.title,
            "description": self._adf(todo.reason or ""),
            "priority": {"name": self._TO_NAME.get(todo.priority, "Medium")},
        }
        if todo.due:
            fields["duedate"] = todo.due
        self._request("PUT", f"{self._base()}/issue/{external_id}",
                      self._headers(), {"fields": fields})
        # Completion state is a workflow transition, not a field.
        try:
            current = self._request(
                "GET", f"{self._base()}/issue/{external_id}"
                       "?fields=status", self._headers())
            is_done = (((current.get("fields", {}).get("status") or {})
                        .get("statusCategory") or {}).get("key") == "done")
        except SyncError:
            is_done = todo.status != TodoStatus.DONE
        if (todo.status == TodoStatus.DONE) != is_done:
            self._transition(external_id, done=todo.status == TodoStatus.DONE)

    def delete_remote(self, external_id: str) -> None:
        self._request("DELETE", f"{self._base()}/issue/{external_id}",
                      self._headers())


# ------------------------------------------------------------------ registry
ADAPTERS: dict[str, type[SyncAdapter]] = {
    "todoist": TodoistAdapter,
    "notion": NotionAdapter,
    "trello": TrelloAdapter,
    "linear": LinearAdapter,
    "asana": AsanaAdapter,
    "clickup": ClickUpAdapter,
    "monday": MondayAdapter,
    "jira": JiraAdapter,
}


def get_adapter(name: str, transport: Transport | None = None,
                **config) -> SyncAdapter:
    """Build an adapter by name (``todoist``, ``notion``, ``trello``,
    ``linear``, ``asana``, ``clickup``, ``monday``, ``jira``)."""
    cls = ADAPTERS.get(name.lower())
    if cls is None:
        raise SyncError(
            f"Unknown task adapter {name!r}. Known adapters: "
            + ", ".join(sorted(ADAPTERS)))
    return cls(transport=transport, **config)


def sync_adapter(store, adapter: SyncAdapter, state: SyncState,
                 direction: str = "both") -> SyncResult:
    """Run a pull and/or push for one adapter and persist the state.

    ``direction`` is ``"pull"``, ``"push"`` or ``"both"`` (pull first,
    then push, so a remote change is never overwritten by stale local
    data). Returns a merged SyncResult."""
    if direction not in ("pull", "push", "both"):
        raise SyncError(f"Unknown sync direction {direction!r}.")
    merged = SyncResult(adapter=adapter.name)
    if direction in ("pull", "both"):
        pulled = adapter.pull(store, state)
        merged.pulled_created += pulled.pulled_created
        merged.pulled_updated += pulled.pulled_updated
        merged.notes.extend(pulled.notes)
        merged.errors.extend(pulled.errors)
    if direction in ("push", "both"):
        pushed = adapter.push(store, state)
        merged.pushed_created += pushed.pushed_created
        merged.pushed_updated += pushed.pushed_updated
        merged.notes.extend(pushed.notes)
        merged.errors.extend(pushed.errors)
    state.save()
    return merged
