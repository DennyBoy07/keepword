"""Tests for keepword.tasks_sync — two-way task sync + CRM adapters.

Every test uses a fake HTTP transport with recorded fixture payloads.
No live accounts, no network.
"""
from __future__ import annotations

import json

import pytest

from keepword.models import Priority, Todo, TodoStatus
from keepword.store import Store
from keepword.tasks_sync import (
    SyncAdapter,
    SyncError,
    SyncState,
    get_adapter,
    sync_adapter,
)


# ------------------------------------------------------------ fake transport
class FakeTransport:
    """Records every call and answers from canned routes.

    A route is (method, url_substring, body_substring_or_None, status,
    payload). The first matching route wins, so add specific routes
    (e.g. a paged follow-up) before general ones.
    """

    def __init__(self):
        self.calls: list[tuple] = []
        self.routes: list[tuple] = []

    def add(self, method, url_contains, status, payload, body_contains=None):
        self.routes.append((method, url_contains, body_contains, status, payload))

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        body_text = (body or b"").decode("utf-8", "replace")
        for m, needle, want_body, status, payload in self.routes:
            if m != method or needle not in url:
                continue
            if want_body is not None and want_body not in body_text:
                continue
            return status, json.dumps(payload).encode("utf-8")
        return 404, json.dumps({"error": f"no route for {method} {url}"}).encode()

    def bodies(self, method=None):
        out = []
        for m, _url, _h, body in self.calls:
            if method is None or m == method:
                out.append(json.loads((body or b"{}").decode("utf-8")))
        return out

    def urls(self, method=None):
        return [u for m, u, _h, _b in self.calls if method is None or m == method]


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "store.json")


@pytest.fixture
def state(tmp_path):
    return SyncState(tmp_path / "sync_state.json")


def _todo(**overrides):
    data = {"id": "t1", "title": "Send the report",
            "updated_at": "2026-12-10T09:00:00+00:00"}
    data.update(overrides)
    return Todo(**data)


# ------------------------------------------------------------------- Todoist
TODOIST_TASK = {
    "id": "td1", "content": "Send the report", "description": "Q4 numbers",
    "due": {"date": "2026-12-17"}, "priority": 4, "is_completed": False,
    "created_at": "2026-12-10T08:00:00Z",
    "updated_at": "2026-12-12T08:00:00Z",
    "url": "https://todoist.com/app/task/td1",
}


def _todoist(monkeypatch, transport):
    monkeypatch.setenv("KEEPWORD_TODOIST_TOKEN", "td-token")
    return get_adapter("todoist", transport=transport)


def test_todoist_list_maps_fields(monkeypatch):
    transport = FakeTransport()
    transport.add("GET", "/tasks", 200, {"results": [TODOIST_TASK],
                                         "next_cursor": None})
    adapter = _todoist(monkeypatch, transport)
    assert adapter.configured()
    tasks = adapter.list_remote()
    assert len(tasks) == 1
    task = tasks[0]
    assert task.external_id == "td1"
    assert task.title == "Send the report"
    assert task.due == "2026-12-17"
    assert task.priority == Priority.P0  # Todoist 4 -> P0
    assert task.completed is False
    assert task.url.endswith("/td1")


def test_todoist_pull_creates_local_todo_and_mapping(monkeypatch, store, state):
    transport = FakeTransport()
    transport.add("GET", "/tasks", 200, {"results": [TODOIST_TASK],
                                         "next_cursor": None})
    adapter = _todoist(monkeypatch, transport)
    result = adapter.pull(store, state)
    assert result.pulled_created == 1
    assert result.errors == []
    todos = store.list_todos("all")
    assert len(todos) == 1
    assert todos[0].title == "Send the report"
    assert todos[0].priority == Priority.P0
    assert todos[0].source_ref.startswith("todoist:")
    mapping = state.mapping("todoist", todos[0].id)
    assert mapping and mapping["external_id"] == "td1"
    # A second pull does not duplicate.
    result2 = adapter.pull(store, state)
    assert result2.pulled_created == 0
    assert len(store.list_todos("all")) == 1


def test_todoist_push_creates_remote(monkeypatch, store, state):
    transport = FakeTransport()
    transport.add("POST", "/tasks", 201,
                  {"id": "td9", "content": "Send the report"})
    adapter = _todoist(monkeypatch, transport)
    todo = _todo()
    store.todos[todo.id] = todo
    result = adapter.push(store, state)
    assert result.pushed_created == 1
    assert result.errors == []
    body = transport.bodies("POST")[0]
    assert body["content"] == "Send the report"
    assert "due_date" not in body  # no due date on this to-do
    mapping = state.mapping("todoist", "t1")
    assert mapping["external_id"] == "td9"
    # Priority mapping, exercised without the store's re-banding:
    transport2 = FakeTransport()
    transport2.add("POST", "/tasks", 201, {"id": "td10"})
    adapter2 = _todoist(monkeypatch, transport2)
    adapter2.create_remote(_todo(priority=Priority.P0))
    assert transport2.bodies("POST")[0]["priority"] == 4  # P0 -> Todoist 4


def test_todoist_push_updates_only_changed(monkeypatch, store, state):
    transport = FakeTransport()
    transport.add("POST", "/tasks/td1", 200, {})
    transport.add("POST", "/tasks/td1/reopen", 200, {})
    adapter = _todoist(monkeypatch, transport)
    todo = _todo(updated_at="2026-12-12T10:00:00+00:00")
    store.todos[todo.id] = todo
    state.set_mapping("todoist", "t1", "td1", "2026-12-10T09:00:00+00:00")
    result = adapter.push(store, state)
    assert result.pushed_updated == 1
    assert any("/tasks/td1" in u for u in transport.urls("POST"))
    # Unchanged since the mapping: no update call at all.
    transport2 = FakeTransport()
    transport2.add("POST", "/tasks/td1", 200, {})
    adapter2 = _todoist(monkeypatch, transport2)
    state.set_mapping("todoist", "t1", "td1", "2026-12-12T10:00:00+00:00")
    result2 = adapter2.push(store, state)
    assert result2.pushed_updated == 0
    assert transport2.calls == []


def test_pull_conflict_newest_wins_with_note(monkeypatch, store, state):
    transport = FakeTransport()
    remote = dict(TODOIST_TASK, content="Send the revised report",
                  updated_at="2026-12-12T08:00:00Z")
    transport.add("GET", "/tasks", 200, {"results": [remote],
                                         "next_cursor": None})
    adapter = _todoist(monkeypatch, transport)
    todo = _todo(title="Send the report",
                 updated_at="2026-12-11T10:00:00+00:00")
    store.todos[todo.id] = todo
    state.set_mapping("todoist", "t1", "td1", "2026-12-10T09:00:00+00:00")
    state.set_last_sync("todoist", "2026-12-10T00:00:00+00:00")
    result = adapter.pull(store, state)
    assert result.pulled_updated == 1
    assert store.todos["t1"].title == "Send the revised report"
    assert any("Conflict" in n for n in result.notes)
    # Local newer: the local title is kept and the conflict is noted.
    transport2 = FakeTransport()
    remote2 = dict(TODOIST_TASK, content="Send the revised report",
                   updated_at="2026-12-11T08:00:00Z")
    transport2.add("GET", "/tasks", 200, {"results": [remote2],
                                          "next_cursor": None})
    adapter2 = _todoist(monkeypatch, transport2)
    store.todos["t1"].title = "Send my version"
    store.todos["t1"].updated_at = "2026-12-12T10:00:00+00:00"
    # The first pull moved last_sync to now; rewind it so both sides
    # count as changed since the last sync again.
    state.set_last_sync("todoist", "2026-12-10T00:00:00+00:00")
    result2 = adapter2.pull(store, state)
    assert store.todos["t1"].title == "Send my version"
    assert any("Conflict" in n for n in result2.notes)


def test_pull_never_deletes_local(monkeypatch, store, state):
    transport = FakeTransport()
    transport.add("GET", "/tasks", 200, {"results": [], "next_cursor": None})
    adapter = _todoist(monkeypatch, transport)
    todo = _todo()
    store.todos[todo.id] = todo
    result = adapter.pull(store, state)
    assert result.pulled_created == 0
    assert "t1" in store.todos  # remote silence never deletes local


def test_todoist_done_push_closes_remote(monkeypatch, store, state):
    transport = FakeTransport()
    transport.add("POST", "/tasks", 201, {"id": "td9"})
    transport.add("POST", "/tasks/td9/close", 204, {})
    adapter = _todoist(monkeypatch, transport)
    todo = _todo(status=TodoStatus.DONE)
    store.todos[todo.id] = todo
    result = adapter.push(store, state)
    assert result.pushed_created == 1
    assert any(u.endswith("/close") for u in transport.urls("POST"))


def test_todoist_delete_is_explicit_only(monkeypatch, store, state):
    transport = FakeTransport()
    transport.add("DELETE", "/tasks/td1", 204, {})
    adapter = _todoist(monkeypatch, transport)
    adapter.delete_remote("td1")
    assert transport.urls("DELETE") == [
        "https://api.todoist.com/api/v1/tasks/td1"]


def test_unconfigured_adapter_raises(monkeypatch):
    monkeypatch.delenv("KEEPWORD_TODOIST_TOKEN", raising=False)
    adapter = get_adapter("todoist", transport=FakeTransport())
    assert not adapter.configured()
    with pytest.raises(SyncError, match="KEEPWORD_TODOIST_TOKEN"):
        adapter.list_remote()


def test_api_error_surfaces(monkeypatch, tmp_path):
    transport = FakeTransport()
    transport.add("GET", "/tasks", 401, {"error": "Unauthorized"})
    adapter = _todoist(monkeypatch, transport)
    with pytest.raises(SyncError, match="HTTP 401"):
        adapter.list_remote()
    # pull() turns the same failure into a result error, not a crash.
    result = adapter.pull(Store(tmp_path / "store.json"),
                          SyncState(tmp_path / "sync_state.json"))
    assert len(result.errors) == 1


def test_unknown_adapter_raises():
    with pytest.raises(SyncError, match="Unknown task adapter"):
        get_adapter("wunderlist")


def test_sync_state_roundtrip(tmp_path):
    path = tmp_path / "sync_state.json"
    s = SyncState(path)
    s.set_mapping("todoist", "t1", "td1", "2026-12-12T00:00:00Z")
    s.set_last_sync("todoist", "2026-12-12T00:00:00Z")
    s.add_note("todoist", "a conflict note")
    s.save()
    s2 = SyncState(path)
    assert s2.mapping("todoist", "t1")["external_id"] == "td1"
    assert s2.external_to_local("todoist", "td1") == "t1"
    assert s2.last_sync("todoist") == "2026-12-12T00:00:00Z"
    assert "a conflict note" in s2._adapter_state("todoist")["notes"][0]["note"]


def test_sync_adapter_both_direction(monkeypatch, store, state):
    transport = FakeTransport()
    transport.add("GET", "/tasks", 200, {"results": [TODOIST_TASK],
                                         "next_cursor": None})
    transport.add("POST", "/tasks", 201, {"id": "td9"})
    transport.add("POST", "/tasks/td9/reopen", 200, {})
    adapter = _todoist(monkeypatch, transport)
    local = _todo(id="t2", title="Local only task",
                  updated_at="2026-12-13T09:00:00+00:00")
    store.todos[local.id] = local
    result = sync_adapter(store, adapter, state, direction="both")
    assert result.pulled_created == 1
    assert result.pushed_created == 1
    assert state.last_sync("todoist")


# -------------------------------------------------------------------- Notion
NOTION_SCHEMA = {"properties": {
    "Name": {"type": "title"},
    "Status": {"type": "status"},
    "Due": {"type": "date"},
    "Priority": {"type": "select"},
}}
NOTION_PAGE = {
    "id": "page1", "url": "https://notion.so/page1",
    "last_edited_time": "2026-12-15T09:00:00.000Z",
    "archived": False,
    "properties": {
        "Name": {"type": "title",
                 "title": [{"plain_text": "Write report"}]},
        "Status": {"type": "status", "status": {"name": "In progress"}},
        "Due": {"type": "date", "date": {"start": "2026-12-17"}},
        "Priority": {"type": "select", "select": {"name": "High"}},
    },
}


def _notion(monkeypatch, transport):
    monkeypatch.setenv("KEEPWORD_NOTION_TOKEN", "secret_notion")
    monkeypatch.setenv("KEEPWORD_NOTION_DATABASE_ID", "db1")
    return get_adapter("notion", transport=transport)


def test_notion_list_maps_properties(monkeypatch):
    transport = FakeTransport()
    transport.add("POST", "/databases/db1/query", 200,
                  {"results": [NOTION_PAGE], "has_more": False})
    adapter = _notion(monkeypatch, transport)
    tasks = adapter.list_remote()
    assert len(tasks) == 1
    task = tasks[0]
    assert task.title == "Write report"
    assert task.due == "2026-12-17"
    assert task.priority == Priority.P1  # High -> P1
    assert task.completed is False
    headers = transport.calls[0][2]
    assert headers["Notion-Version"] == "2022-06-28"


def test_notion_list_done_status_maps_completed(monkeypatch):
    page = json.loads(json.dumps(NOTION_PAGE))
    page["properties"]["Status"]["status"]["name"] = "Done"
    transport = FakeTransport()
    transport.add("POST", "/databases/db1/query", 200,
                  {"results": [page], "has_more": False})
    adapter = _notion(monkeypatch, transport)
    assert adapter.list_remote()[0].completed is True


def test_notion_create_uses_schema(monkeypatch, store, state):
    transport = FakeTransport()
    transport.add("GET", "/databases/db1", 200, NOTION_SCHEMA)
    transport.add("POST", "/pages", 200, {"id": "page_new"})
    adapter = _notion(monkeypatch, transport)
    todo = _todo(title="Write report", due="2026-12-17", priority=Priority.P1)
    external_id = adapter.create_remote(todo)
    assert external_id == "page_new"
    body = transport.bodies("POST")[0]
    assert body["parent"] == {"database_id": "db1"}
    title = body["properties"]["Name"]["title"][0]["text"]["content"]
    assert title == "Write report"
    assert body["properties"]["Due"] == {"date": {"start": "2026-12-17"}}
    assert body["properties"]["Priority"] == {"select": {"name": "High"}}


def test_notion_delete_archives(monkeypatch):
    transport = FakeTransport()
    transport.add("PATCH", "/pages/page1", 200, {})
    adapter = _notion(monkeypatch, transport)
    adapter.delete_remote("page1")
    body = transport.bodies("PATCH")[0]
    assert body == {"archived": True}  # Notion has no delete; archive only


# -------------------------------------------------------------------- Trello
TRELLO_CARD = {
    "id": "card1", "name": "Ship the deck", "desc": "Q4 board deck",
    "due": "2026-12-18T10:00:00.000Z", "dueComplete": False,
    "dateLastActivity": "2026-12-14T11:00:00.000Z",
    "idList": "list1", "shortUrl": "https://trello.com/c/card1",
    "closed": False,
}


def _trello(monkeypatch, transport):
    monkeypatch.setenv("KEEPWORD_TRELLO_API_KEY", "trello-key")
    monkeypatch.setenv("KEEPWORD_TRELLO_TOKEN", "trello-token")
    monkeypatch.setenv("KEEPWORD_TRELLO_BOARD_ID", "board1")
    monkeypatch.setenv("KEEPWORD_TRELLO_LIST_ID", "list1")
    return get_adapter("trello", transport=transport)


def test_trello_list_create_update_delete(monkeypatch):
    transport = FakeTransport()
    transport.add("GET", "/boards/board1/cards", 200, [TRELLO_CARD])
    transport.add("POST", "/cards", 200, {"id": "card9"})
    transport.add("PUT", "/cards/card1", 200, {})
    transport.add("DELETE", "/cards/card1", 200, {})
    adapter = _trello(monkeypatch, transport)
    tasks = adapter.list_remote()
    assert len(tasks) == 1
    assert tasks[0].title == "Ship the deck"
    assert tasks[0].due == "2026-12-18"
    assert adapter.create_remote(_todo(title="New card")) == "card9"
    adapter.update_remote("card1", _todo(title="Ship the deck v2"))
    adapter.delete_remote("card1")
    assert any("key=trello-key" in u and "token=trello-token" in u
               for u in transport.urls())


def test_trello_done_list_marks_completed(monkeypatch):
    monkeypatch.setenv("KEEPWORD_TRELLO_DONE_LIST_ID", "done-list")
    transport = FakeTransport()
    card = dict(TRELLO_CARD, idList="done-list", dueComplete=False)
    transport.add("GET", "/boards/board1/cards", 200, [card])
    adapter = _trello(monkeypatch, transport)
    assert adapter.list_remote()[0].completed is True


# -------------------------------------------------------------------- Linear
LINEAR_ISSUE = {
    "id": "lin1", "title": "Fix login bug", "description": "500 on submit",
    "priority": 2, "dueDate": "2026-12-19",
    "state": {"name": "In Progress", "type": "started"},
    "updatedAt": "2026-12-13T10:00:00Z",
    "url": "https://linear.app/team/issue/ENG-1",
}


def _linear(monkeypatch, transport):
    monkeypatch.setenv("KEEPWORD_LINEAR_API_KEY", "lin_key")
    monkeypatch.setenv("KEEPWORD_LINEAR_TEAM_ID", "team-uuid")
    return get_adapter("linear", transport=transport)


def test_linear_list_maps_issue(monkeypatch):
    transport = FakeTransport()
    transport.add("POST", "/graphql", 200,
                  {"data": {"viewer": {"assignedIssues": {"nodes": [LINEAR_ISSUE]}}}},
                  body_contains="assignedIssues")
    adapter = _linear(monkeypatch, transport)
    tasks = adapter.list_remote()
    assert len(tasks) == 1
    assert tasks[0].title == "Fix login bug"
    assert tasks[0].priority == Priority.P1  # Linear 2 (High) -> P1
    assert tasks[0].due == "2026-12-19"
    assert tasks[0].completed is False
    headers = transport.calls[0][2]
    assert headers["Authorization"] == "lin_key"  # no Bearer prefix


def test_linear_create_and_complete(monkeypatch):
    transport = FakeTransport()
    transport.add("POST", "/graphql", 200,
                  {"data": {"issueCreate": {"success": True,
                                            "issue": {"id": "lin9"}}}},
                  body_contains="issueCreate")
    transport.add("POST", "/graphql", 200,
                  {"data": {"team": {"states": {"nodes": [
                      {"id": "state-done", "type": "completed"}]}}}},
                  body_contains="states")
    transport.add("POST", "/graphql", 200,
                  {"data": {"issueUpdate": {"success": True}}},
                  body_contains="issueUpdate")
    adapter = _linear(monkeypatch, transport)
    todo = _todo(title="Fix login bug", status=TodoStatus.DONE)
    assert adapter.create_remote(todo) == "lin9"
    body = transport.bodies("POST")[0]
    assert body["variables"]["input"]["teamId"] == "team-uuid"
    assert body["variables"]["input"]["title"] == "Fix login bug"
    # The done to-do triggered a move to the completed workflow state.
    assert any("state-done" in json.dumps(b) for b in transport.bodies("POST"))


def test_linear_create_needs_team_id(monkeypatch):
    monkeypatch.setenv("KEEPWORD_LINEAR_API_KEY", "lin_key")
    monkeypatch.delenv("KEEPWORD_LINEAR_TEAM_ID", raising=False)
    adapter = get_adapter("linear", transport=FakeTransport())
    with pytest.raises(SyncError, match="KEEPWORD_LINEAR_TEAM_ID"):
        adapter.create_remote(_todo())


# -------------------------------------------------------------------- Asana
ASANA_TASK = {
    "gid": "as1", "name": "Review contract", "notes": "Legal review",
    "completed": False, "due_on": "2026-12-20",
    "modified_at": "2026-12-13T09:00:00.000Z",
    "permalink_url": "https://app.asana.com/0/1/as1",
}


def _asana(monkeypatch, transport):
    monkeypatch.setenv("KEEPWORD_ASANA_TOKEN", "asana-token")
    monkeypatch.setenv("KEEPWORD_ASANA_WORKSPACE_GID", "ws1")
    return get_adapter("asana", transport=transport)


def test_asana_list_paginates(monkeypatch):
    transport = FakeTransport()
    transport.add("GET", "offset=abc", 200,
                  {"data": [], "next_page": None})
    transport.add("GET", "/tasks?workspace", 200,
                  {"data": [ASANA_TASK], "next_page": {"offset": "abc"}})
    adapter = _asana(monkeypatch, transport)
    tasks = adapter.list_remote()
    assert len(tasks) == 1
    assert tasks[0].title == "Review contract"
    assert tasks[0].due == "2026-12-20"
    assert len(transport.urls("GET")) == 2


def test_asana_create_update_delete(monkeypatch):
    transport = FakeTransport()
    transport.add("POST", "/tasks", 201, {"data": {"gid": "as9"}})
    transport.add("PUT", "/tasks/as1", 200, {"data": {"gid": "as1"}})
    transport.add("DELETE", "/tasks/as1", 200, {"data": {}})
    adapter = _asana(monkeypatch, transport)
    assert adapter.create_remote(_todo(title="Review contract")) == "as9"
    body = transport.bodies("POST")[0]
    assert body["data"]["workspace"] == "ws1"
    adapter.update_remote("as1", _todo(title="Review contract",
                                       status=TodoStatus.DONE))
    put_body = transport.bodies("PUT")[0]
    assert put_body["data"]["completed"] is True
    adapter.delete_remote("as1")
    assert transport.urls("DELETE")


# ------------------------------------------------------------------ ClickUp
CLICKUP_TASK = {
    "id": "cu1", "name": "Draft launch post",
    "description": "For the blog", "due_date": "1797984000000",
    "status": {"status": "in progress", "type": "open"},
    "priority": {"priority": "high"},
    "date_updated": "1797897600000",
    "url": "https://app.clickup.com/t/cu1",
}


def _clickup(monkeypatch, transport):
    monkeypatch.setenv("KEEPWORD_CLICKUP_TOKEN", "pk_clickup")
    monkeypatch.setenv("KEEPWORD_CLICKUP_LIST_ID", "list9")
    return get_adapter("clickup", transport=transport)


def test_clickup_list_maps_ms_dates(monkeypatch):
    transport = FakeTransport()
    transport.add("GET", "/task?archived", 200,
                  {"tasks": [CLICKUP_TASK], "last_page": True})
    adapter = _clickup(monkeypatch, transport)
    tasks = adapter.list_remote()
    assert len(tasks) == 1
    assert tasks[0].title == "Draft launch post"
    assert tasks[0].due == "2026-12-23"  # 1797984000000 ms -> 2026-12-23 UTC
    assert tasks[0].priority == Priority.P1  # high -> P1
    assert tasks[0].completed is False
    headers = transport.calls[0][2]
    assert headers["Authorization"] == "pk_clickup"  # bare token, no Bearer


def test_clickup_create_and_complete(monkeypatch):
    transport = FakeTransport()
    transport.add("GET", "/list/list9", 200,
                  {"statuses": [{"status": "to do", "type": "open"},
                                {"status": "complete", "type": "done"}]})
    transport.add("POST", "/list/list9/task", 200, {"id": "cu9"})
    adapter = _clickup(monkeypatch, transport)
    todo = _todo(title="Draft launch post", due="2026-12-23",
                 status=TodoStatus.DONE)
    assert adapter.create_remote(todo) == "cu9"
    body = transport.bodies("POST")[0]
    assert body["name"] == "Draft launch post"
    assert body["due_date"] == 1797984000000
    assert body["status"] == "complete"  # done -> the List's done status


# ------------------------------------------------------------------- monday
MONDAY_ITEM = {
    "id": "777", "name": "Ship v1", "updated_at": "2026-12-14T10:00:00Z",
    "column_values": [
        {"id": "date1", "text": "2026-12-18", "type": "date",
         "value": json.dumps({"date": "2026-12-18"})},
        {"id": "status1", "text": "Done", "type": "status",
         "value": json.dumps({"label": "Done"})},
    ],
}
MONDAY_BOARD = {"boards": [{
    "columns": [{"id": "date1", "title": "Due", "type": "date"},
                {"id": "status1", "title": "Status", "type": "status"}],
    "items_page": {"items": [MONDAY_ITEM]},
}]}


def _monday(monkeypatch, transport):
    monkeypatch.setenv("KEEPWORD_MONDAY_TOKEN", "monday-token")
    monkeypatch.setenv("KEEPWORD_MONDAY_BOARD_ID", "board7")
    monkeypatch.setenv("KEEPWORD_MONDAY_DUE_COLUMN_ID", "date1")
    monkeypatch.setenv("KEEPWORD_MONDAY_STATUS_COLUMN_ID", "status1")
    return get_adapter("monday", transport=transport)


def test_monday_list_maps_columns(monkeypatch):
    transport = FakeTransport()
    transport.add("POST", "/v2", 200, {"data": MONDAY_BOARD},
                  body_contains="items_page")
    adapter = _monday(monkeypatch, transport)
    tasks = adapter.list_remote()
    assert len(tasks) == 1
    assert tasks[0].title == "Ship v1"
    assert tasks[0].due == "2026-12-18"
    assert tasks[0].completed is True  # status column text "Done"
    headers = transport.calls[0][2]
    assert headers["API-Version"] == "2026-10"


def test_monday_create_update_archive(monkeypatch):
    transport = FakeTransport()
    transport.add("POST", "/v2", 200,
                  {"data": {"create_item": {"id": "888"}}},
                  body_contains="create_item")
    transport.add("POST", "/v2", 200,
                  {"data": {"change_multiple_column_values": {"id": "777"}}},
                  body_contains="change_multiple_column_values")
    transport.add("POST", "/v2", 200,
                  {"data": {"archive_item": {"id": "777"}}},
                  body_contains="archive_item")
    adapter = _monday(monkeypatch, transport)
    assert adapter.create_remote(_todo(title="Ship v1", due="2026-12-18")) == "888"
    create_body = transport.bodies("POST")[0]
    values = json.loads(create_body["variables"]["values"])
    assert values["date1"] == {"date": "2026-12-18"}
    adapter.update_remote("777", _todo(title="Ship v1",
                                       status=TodoStatus.DONE))
    update_body = transport.bodies("POST")[1]
    update_values = json.loads(update_body["variables"]["values"])
    assert update_values["status1"] == {"label": "Done"}
    adapter.delete_remote("777")  # archives, does not permanently delete
    assert any("archive_item" in json.dumps(b)
               for b in transport.bodies("POST"))


# --------------------------------------------------------------------- Jira
JIRA_ISSUE = {
    "key": "PROJ-1",
    "self": "https://team.atlassian.net/rest/api/3/issue/1",
    "fields": {
        "summary": "Fix checkout bug",
        "description": {"type": "doc", "version": 1, "content": [
            {"type": "paragraph", "content": [
                {"type": "text", "text": "Fails on submit"}]}]},
        "status": {"statusCategory": {"key": "new"}},
        "duedate": "2026-12-19",
        "priority": {"name": "High"},
        "updated": "2026-12-13T09:00:00.000+0000",
    },
}


def _jira(monkeypatch, transport):
    monkeypatch.setenv("KEEPWORD_JIRA_SITE", "team")
    monkeypatch.setenv("KEEPWORD_JIRA_EMAIL", "user@example.com")
    monkeypatch.setenv("KEEPWORD_JIRA_API_TOKEN", "jira-token")
    monkeypatch.setenv("KEEPWORD_JIRA_PROJECT_KEY", "PROJ")
    return get_adapter("jira", transport=transport)


def test_jira_list_maps_issue(monkeypatch):
    transport = FakeTransport()
    transport.add("GET", "/search/jql", 200,
                  {"issues": [JIRA_ISSUE], "nextPageToken": None})
    adapter = _jira(monkeypatch, transport)
    tasks = adapter.list_remote()
    assert len(tasks) == 1
    assert tasks[0].external_id == "PROJ-1"
    assert tasks[0].title == "Fix checkout bug"
    assert tasks[0].description == "Fails on submit"  # ADF -> plain text
    assert tasks[0].due == "2026-12-19"
    assert tasks[0].priority == Priority.P1  # High -> P1
    assert tasks[0].completed is False
    import base64
    expected = base64.b64encode(b"user@example.com:jira-token").decode()
    assert transport.calls[0][2]["Authorization"] == "Basic " + expected


def test_jira_create_uses_adf_and_project(monkeypatch):
    transport = FakeTransport()
    transport.add("POST", "/issue", 201, {"key": "PROJ-2", "id": "10001"})
    adapter = _jira(monkeypatch, transport)
    todo = _todo(title="Fix checkout bug")
    todo.reason = "Fails on submit"
    assert adapter.create_remote(todo) == "PROJ-2"
    body = transport.bodies("POST")[0]
    fields = body["fields"]
    assert fields["project"] == {"key": "PROJ"}
    assert fields["issuetype"] == {"name": "Task"}
    assert fields["description"]["type"] == "doc"  # ADF, not plain text
    assert fields["priority"] == {"name": "Medium"}


def test_jira_update_completes_via_transition(monkeypatch):
    transport = FakeTransport()
    transport.add("PUT", "/issue/PROJ-1", 204, {})
    transport.add("GET", "/issue/PROJ-1?fields=status", 200,
                  {"fields": {"status": {"statusCategory": {"key": "new"}}}})
    transport.add("GET", "/issue/PROJ-1/transitions", 200,
                  {"transitions": [{"id": "31", "to": {"statusCategory": {"key": "done"}}}]})
    transport.add("POST", "/issue/PROJ-1/transitions", 204, {})
    adapter = _jira(monkeypatch, transport)
    adapter.update_remote("PROJ-1", _todo(title="Fix checkout bug",
                                           status=TodoStatus.DONE))
    transition_body = transport.bodies("POST")[0]
    assert transition_body == {"transition": {"id": "31"}}


def test_all_adapters_registered():
    names = {"todoist", "notion", "trello", "linear", "asana",
             "clickup", "monday", "jira"}
    registered = {c.name for c in SyncAdapter.__subclasses__()}
    assert names <= registered
    for name in names:
        assert get_adapter(name, transport=FakeTransport()).name == name
