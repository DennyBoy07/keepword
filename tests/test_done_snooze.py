"""Tests for manual check-off / snooze (CLI + MCP), added after the
v0.5.0 re-comparison found no surface exposed store.complete_todo /
snooze_todo — so `undo` from the CLI could only revert auto check-offs.
"""
from __future__ import annotations

from datetime import date

from keepword.__main__ import main
from keepword.mcp_server import MCPServer
from keepword.models import Todo, TodoStatus
from keepword.store import Store

TODAY = date(2026, 12, 16)


def _store_with_todo(tmp_path):
    store = Store(tmp_path / "store.json")
    todo = Todo(id="td-test", title="Send the report",
                source_ref="Added manually", reason="Added manually")
    store.merge_todos([todo], TODAY)
    store.save()
    return store


def test_cli_done_marks_done_and_undo_reverts(tmp_path, capsys):
    store_path = tmp_path / "store.json"
    _store_with_todo(tmp_path)
    assert main(["--store", str(store_path), "done", "td-test",
                 "--reason", "Sent it"]) == 0
    assert "Done: Send the report" in capsys.readouterr().out
    store = Store(store_path)
    assert store.get_todo("td-test").status == TodoStatus.DONE
    assert store.get_todo("td-test").done_reason == "Sent it"
    assert main(["--store", str(store_path), "undo"]) == 0
    assert Store(store_path).get_todo("td-test").status == TodoStatus.ACTIVE


def test_cli_done_unknown_id(tmp_path, capsys):
    _store_with_todo(tmp_path)
    assert main(["--store", str(tmp_path / "store.json"),
                 "done", "nope"]) == 1
    assert "not found" in capsys.readouterr().out.lower()


def test_cli_snooze_defaults_to_tomorrow_and_undo_reverts(tmp_path, capsys):
    store_path = tmp_path / "store.json"
    _store_with_todo(tmp_path)
    assert main(["--store", str(store_path), "snooze", "td-test"]) == 0
    out = capsys.readouterr().out
    assert "Snoozed: Send the report until" in out
    store = Store(store_path)
    assert store.get_todo("td-test").status == TodoStatus.SNOOZED
    assert store.get_todo("td-test").snoozed_until != ""
    assert main(["--store", str(store_path), "undo"]) == 0
    assert Store(store_path).get_todo("td-test").status == TodoStatus.ACTIVE


def test_cli_snooze_explicit_date(tmp_path):
    store_path = tmp_path / "store.json"
    _store_with_todo(tmp_path)
    assert main(["--store", str(store_path), "snooze", "td-test",
                 "--until", "2026-12-20"]) == 0
    assert (Store(store_path).get_todo("td-test").snoozed_until
            == "2026-12-20")


def test_mcp_complete_and_snooze_tools(tmp_path):
    store = _store_with_todo(tmp_path)
    server = MCPServer(store)
    tools = server.handle({"jsonrpc": "2.0", "id": 1,
                           "method": "tools/list", "params": {}})
    names = {t["name"] for t in tools["result"]["tools"]}
    assert {"complete_todo", "snooze_todo"} <= names
    assert len(tools["result"]["tools"]) == 11
    resp = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                          "params": {"name": "complete_todo",
                                     "arguments": {"todo_id": "td-test",
                                                   "reason": "Sent it"}}})
    assert "Done: Send the report" in resp["result"]["content"][0]["text"]
    assert Store(tmp_path / "store.json").get_todo("td-test").status \
        == TodoStatus.DONE
    # Snooze after undo: complete -> undo -> snooze works.
    store.undo()
    resp = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                          "params": {"name": "snooze_todo",
                                     "arguments": {"todo_id": "td-test",
                                                   "until": "2026-12-20"}}})
    assert "until 2026-12-20" in resp["result"]["content"][0]["text"]
    resp = server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                          "params": {"name": "complete_todo",
                                     "arguments": {"todo_id": "nope"}}})
    assert "not found" in resp["result"]["content"][0]["text"].lower()
