"""Offline demo: ingest the built-in samples, extract to-dos and promises,
prioritize the list, print it with a morning brief — no accounts, no
network, no credentials.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from .approval import ApprovalGate, draft_follow_up
from .brief import evening_summary, morning_brief
from .extract import extract_from_item
from .ingest import load_samples
from .prioritize import counters
from .store import Store


def run_demo(store_path: str | Path | None = None, today: date | None = None) -> dict:
    """Run the demo against a fresh in-memory-backed store file.
    Returns a summary dict (also printed by the CLI)."""
    today = today or date(2026, 12, 16)  # fixed demo date, deterministic
    path = Path(store_path) if store_path else Path("keepword-demo-store.json")
    if path.exists():
        path.unlink()
    store = Store(path)
    items = load_samples()
    all_todos, all_promises = [], []
    for item in items:
        todos, promises = extract_from_item(item, today)
        all_todos.extend(todos)
        all_promises.extend(promises)
    merged = store.merge_todos(all_todos, today)
    merged_promises = store.merge_promises(all_promises)
    store.save()

    # Calendar (mock sample events): merged for prep/brief context. The
    # demo does not extract to-dos from them — their commitments are
    # already covered by the sample email/notes, and re-extraction would
    # only duplicate the same items.
    from .calendar import sample_events
    cal_events = sample_events()
    merged_ev = store.merge_events(cal_events)
    store.save()

    active = store.list_todos("active", today)
    c = counters(list(store.todos.values()), today)
    print("Keepword demo — offline, mock provider, no accounts")
    print(f"Ingested {len(items)} source items "
          f"({merged['added']} to-dos surfaced, {merged['updated']} updated, "
          f"{merged_promises['added']} promises tracked)")
    print(f"Surfaced {c['surfaced']} · Done today {c['done_today']} · "
          f"Cleaned {c['cleaned']} · Monitoring {c['monitoring']}")
    print("\nYour prioritized list:")
    for t in active:
        due = f" — due {t.due} ({t.due_label})" if t.due else ""
        print(f"  [{t.priority.value}] {t.title}{due}")
        print(f"      {t.source_ref} · {t.reason}")
    print("\n" + morning_brief(store, today))
    # Approval gate: draft a follow-up for the top item someone owes the
    # user (the natural follow-up direction), else the top item.
    gate = ApprovalGate(store)
    mock_sends = 0
    if active:
        top = next((t for t in active if t.owed_by), active[0])
        subject, body = draft_follow_up(top)
        draft = gate.create_draft("follow_up", subject, body,
                                  target=top.owed_by or top.owed_to or "",
                                  todo_id=top.id,
                                  via="slack", address="#general")
        print(f"\nDraft created and awaiting approval (nothing sent): "
              f"{draft.id} — {subject}")
        print(f"  {body}")
        # Approve it, then send it through the MOCK transport: the send
        # is recorded, nothing actually leaves the machine.
        from .send import MockTransport
        gate.approve(draft.id, by="demo")
        mock = MockTransport()
        result = gate.send_approved(draft.id, mock)
        mock_sends = len(mock.sent)
        print(f"\nApproved + sent via mock transport ({result['via']} → "
              f"{result.get('channel')}): recorded, nothing actually sent.")
    # Urgent nudge: one mock notification per urgent (P0 / overdue) item.
    from .notify import MockNotifier, nudge_urgent
    mock_notifier = MockNotifier()
    nudge_results = nudge_urgent(store, today, notifier=mock_notifier)
    print(f"\nUrgent nudges fired (mock notifier): {len(nudge_results)}")
    for n in mock_notifier.notifications:
        print(f"  🔔 {n['title']}")
    print("\n" + evening_summary(store, today))
    print(f"\nDemo store saved to {path} — inspect it with:")
    print(f"  python -m keepword --store {path} list")
    return {
        "ingested": len(items),
        "todos_added": merged["added"],
        "todos_updated": merged["updated"],
        "promises_added": merged_promises["added"],
        "active": len(active),
        "counters": c,
        "mock_sends": mock_sends,
        "nudges": len(nudge_results),
        "events": merged_ev["added"],
        "store": str(path),
    }
