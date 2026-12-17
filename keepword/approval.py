"""Human approval gate.

Bond's central safety behaviour: nothing goes out until the human
approves it. Keepword enforces the same rule locally:

- Drafts (follow-up emails, delegation hand-offs, external check-offs,
  deletions) are created as data with status "pending".
- Nothing is sent, done externally, or deleted while a draft is pending.
- approve() / deny() are explicit, recorded with who and when, and
  written to an audit log.
- Destructive actions are blocked outright unless a draft exists and was
  approved — there is no code path that deletes or sends without one.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from .models import DraftAction, Todo, _now_iso
from .store import Store
from .style import StyleProfile, apply_style, style_hint

BLOCKED_WITHOUT_DRAFT = ("delete", "send", "external_check_off")


class ApprovalGate:
    def __init__(self, store: Store):
        self.store = store

    def create_draft(self, kind: str, title: str, body: str,
                     target: str = "", todo_id: str = "",
                     via: str = "", address: str = "") -> DraftAction:
        draft = DraftAction(
            id="df_" + re.sub(r"\W", "", _now_iso())[-12:]
            + str(len(self.store.drafts)),
            kind=kind, title=title, body=body, target=target, todo_id=todo_id,
            via=via, address=address,
        )
        self.store.drafts[draft.id] = draft
        self.store.log("draft_created", f"{kind}: {title}")
        self.store.save()
        return draft

    def approve(self, draft_id: str, by: str = "user") -> DraftAction | None:
        draft = self.store.drafts.get(draft_id)
        if draft is None or draft.status != "pending":
            return None
        draft.status = "approved"
        draft.decided_at = _now_iso()
        draft.decided_by = by
        self.store.log("draft_approved", f"{draft.kind}: {draft.title} (by {by})")
        self.store.save()
        return draft

    def deny(self, draft_id: str, by: str = "user") -> DraftAction | None:
        draft = self.store.drafts.get(draft_id)
        if draft is None or draft.status != "pending":
            return None
        draft.status = "denied"
        draft.decided_at = _now_iso()
        draft.decided_by = by
        self.store.log("draft_denied", f"{draft.kind}: {draft.title} (by {by})")
        self.store.save()
        return draft

    def send_approved(self, draft_id: str, transport, via: str = "",
                      address: str = "", by: str = "user") -> dict | None:
        """Send an APPROVED draft through a transport.

        Refuses (returns None, logs "send_blocked") unless the draft
        exists and its status is "approved" — pending or denied drafts
        can never send, and there is no code path around this gate.
        On success the draft becomes "sent" and the send is audit-logged;
        on a transport failure the draft stays "approved" so the user
        can retry, and the failure is logged.

        ``via``/``address`` override the draft's stored channel; with
        neither, the draft's own via/address are used.
        """
        draft = self.store.drafts.get(draft_id)
        if draft is None:
            return None
        if draft.status != "approved":
            self.store.log(
                "send_blocked",
                f"{draft.kind}: {draft.title} (status {draft.status} — "
                "only approved drafts can send)")
            self.store.save()
            return None
        channel = (via or draft.via or "").lower()
        dest = address or draft.address or draft.target
        try:
            if channel == "email":
                if "@" not in dest:
                    raise ValueError(
                        f"Email send needs an email address, got {dest!r}. "
                        "Set --address name@example.com on the draft.")
                result = transport.send_email(dest, draft.title, draft.body)
            elif channel == "slack":
                if not dest:
                    raise ValueError(
                        "Slack send needs a channel (id or #name). "
                        "Set --address on the draft.")
                text = f"{draft.title}\n{draft.body}"
                result = transport.post_slack(dest, text)
            else:
                raise ValueError(
                    "No send channel on this draft. Set --via email|slack "
                    "and --address when drafting, or pass them to send.")
        except Exception as exc:  # noqa: BLE001 — failed send, keep approved
            self.store.log("send_failed", f"{draft.kind}: {draft.title} ({exc})")
            self.store.save()
            raise
        if result.get("ok"):
            draft.status = "sent"
            draft.decided_by = by
            self.store.log(
                "sent", f"{draft.kind}: {draft.title} via {channel} "
                f"to {dest} ({result.get('transport', '?')})")
            self.store.save()
        else:
            self.store.log(
                "send_failed",
                f"{draft.kind}: {draft.title} ({result.get('detail', '')})")
            self.store.save()
        return result

    def pending(self) -> list[DraftAction]:
        return [d for d in self.store.drafts.values() if d.status == "pending"]

    def is_approved(self, draft_id: str) -> bool:
        draft = self.store.drafts.get(draft_id)
        return draft is not None and draft.status == "approved"

    def require_approval(self, kind: str, draft_id: str = "") -> bool:
        """True if this action needs an approved draft first. Destructive
        kinds always do; a draft id that is not approved blocks."""
        if kind in BLOCKED_WITHOUT_DRAFT:
            return not (draft_id and self.is_approved(draft_id))
        return False


def draft_follow_up(todo: Todo, provider=None, recipient: str = "",
                    style: StyleProfile | None = None) -> tuple[str, str]:
    """Draft a follow-up message about a to-do, in the user's voice.

    With no provider, a plain template is used. With a provider, the
    model drafts it. With a learned ``style`` (see style.py — learned
    only from the user's own sent mail, stored locally), the draft is
    adjusted to it: the style is described to the model, and the
    finished text gets the user's usual greeting / sign-off. With no
    style, the draft is exactly as before. Either way the result is a
    DRAFT — sending needs approval through ApprovalGate."""
    who = recipient or todo.owed_by or todo.owed_to or "there"
    subject = f"Following up: {todo.title}"
    hint = style_hint(style)
    if provider is not None:
        system = "You draft short work follow-ups. Be concise and human."
        if hint:
            system += " " + hint
        body = provider.complete(
            f"Write a short, polite follow-up message to {who} about this "
            f"task: {todo.title}. Due: {todo.due or 'no due date'}. Keep it "
            f"to 2-3 sentences, friendly, in first person.",
            system=system,
        )
    else:
        body = (
            f"Hi {who} — just following up on this: {todo.title}. "
            f"It's due {todo.due or 'soon'} on my list. "
            f"Could you share a quick update when you get a moment? Thanks!"
        )
    return subject, apply_style(body, style)


def draft_delegation(todo: Todo, to: str, provider=None,
                     style: StyleProfile | None = None) -> tuple[str, str]:
    """Draft a hand-off note for delegating a to-do to someone.

    ``style`` works as in draft_follow_up: a learned style is described
    to the model and applied to the finished text; no style, plain
    draft as before."""
    subject = f"Handing over: {todo.title}"
    hint = style_hint(style)
    if provider is not None:
        system = "You draft short task hand-off notes. Be clear and kind."
        if hint:
            system += " " + hint
        body = provider.complete(
            f"Write a short hand-off note delegating this task to {to}: "
            f"{todo.title}. Due: {todo.due or 'no due date'}. Include what "
            f"is needed and by when, in 2-3 sentences.",
            system=system,
        )
    else:
        body = (
            f"Hi {to} — could you take this one on? {todo.title}. "
            f"It is due {todo.due or 'soon'}. "
            f"Let me know if anything is unclear — happy to help. Thanks!"
        )
    return subject, apply_style(body, style)


def create_delegation(store, todo: Todo, to: str, provider=None,
                      via: str = "", address: str = "",
                      style: StyleProfile | None = None) -> DraftAction:
    """Delegate a to-do: draft the hand-off note AND move the item to
    Monitoring (tracked under Monitoring until it is done).

    The hand-off itself is only a DRAFT — it is sent only after explicit
    approval through ApprovalGate.send_approved, using the same live
    senders as follow-ups."""
    gate = ApprovalGate(store)
    subject, body = draft_delegation(todo, to, provider=provider, style=style)
    draft = gate.create_draft("delegate", subject, body, target=to,
                              todo_id=todo.id, via=via, address=address)
    store.delegate_todo(todo.id, to)
    return draft
