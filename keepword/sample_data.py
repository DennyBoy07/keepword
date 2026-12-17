"""Sample email / Slack / meeting-notes data for the offline demo and tests.

Fictional people and companies. Used only so `python -m keepword demo`
runs with no accounts, no network, and no credentials.
"""
from __future__ import annotations

SAMPLE_ITEMS = [
    {
        "kind": "email",
        "source_id": "sample-email-1",
        "sender": "Ana Sharma",
        "subject": "Q4 numbers — need them by Friday",
        "body": (
            "Hi,\n\nCan you please send me the Q4 sales numbers by Friday? "
            "The board meeting is Monday and I need them for the deck.\n\n"
            "Thanks,\nAna"
        ),
        "received_at": "2026-12-16",
        "thread": "Inbox",
    },
    {
        "kind": "email",
        "source_id": "sample-email-2",
        "sender": "Ravi Patel",
        "subject": "Re: Vendor invoice",
        "body": (
            "I'll share the updated vendor invoice by tomorrow. "
            "Also, please review the new contract draft when you get a chance."
        ),
        "received_at": "2026-12-16",
        "thread": "Inbox",
    },
    {
        "kind": "slack",
        "source_id": "sample-slack-1",
        "sender": "Meera",
        "subject": "",
        "body": (
            "Urgent — the client demo is blocked until we fix the login bug. "
            "Could you check the login flow today? This is blocking the release."
        ),
        "received_at": "2026-12-16",
        "thread": "#product",
    },
    {
        "kind": "slack",
        "source_id": "sample-slack-2",
        "sender": "Dev",
        "subject": "",
        "body": (
            "Heads up: Karthik owes us the launch plan. He said he will send "
            "it by Thursday."
        ),
        "received_at": "2026-12-16",
        "thread": "#general",
    },
    {
        "kind": "slack",
        "source_id": "sample-slack-3",
        "sender": "Priya",
        "subject": "",
        "body": "TODO: book the offsite venue for next week.",
        "received_at": "2026-12-16",
        "thread": "#ops",
    },
    {
        "kind": "notes",
        "source_id": "sample-notes-1",
        "sender": "Ana Sharma",
        "subject": "Weekly sync with Ana",
        "body": (
            "Ana: I'll send the pricing proposal by Friday.\n"
            "You: I promise to share the hiring plan by Monday.\n"
            "Action: follow up with the design team about the new homepage."
        ),
        "received_at": "2026-12-15",
        "thread": "Weekly sync with Ana",
    },
    {
        "kind": "notes",
        "source_id": "sample-notes-2",
        "sender": "Karthik",
        "subject": "Launch planning",
        "body": (
            "Karthik: I owe you the launch plan — sending it by Thursday.\n"
            "Please prepare the launch checklist before Friday."
        ),
        "received_at": "2026-12-15",
        "thread": "Launch planning",
    },
]
