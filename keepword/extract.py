"""Rule-based extraction of to-dos and promises from text.

Deterministic and offline: no model call is needed for the common
commitment / request patterns. A model provider (see providers.py) can be
consulted for ambiguous text, but the extractor never depends on it.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Optional

from .models import Priority, Promise, SourceItem, Todo, fingerprint

# --- commitment / request patterns ---------------------------------------
# Each pattern captures (owner-group, task-group) where possible. Patterns
# are deliberately conservative: they must contain a verb phrase that
# reads like a commitment or a request, not just a keyword.

_COMMIT_PATTERNS = [
    # "I'll send the report by Friday" / "I will send ..."
    re.compile(
        r"\b(?:i'?ll|i will|i'?m going to|i am going to)\s+"
        r"(?P<task>[a-z][^.;\n?!]{3,120})",
        re.IGNORECASE,
    ),
    # "I owe you the numbers" / "I owe Priya the deck"
    re.compile(
        r"\bi owe (?:you|(?P<who>[A-Z][a-z]+))?\s*(?P<task>the [^.;\n?!—]{3,100}|[a-z][^.;\n?!—]{3,100})",
        re.IGNORECASE,
    ),
    # "I promise to ..." / "I promised ..."
    re.compile(
        r"\bi (?:promise|promised)(?: to)?\s+(?P<task>[a-z][^.;\n?!]{3,120})",
        re.IGNORECASE,
    ),
    # "Can you send me the file?" / "Could you please review..."
    re.compile(
        r"\b(?:can|could|would) you (?:please )?(?P<task>[a-z][^.;\n?!]{3,120})",
        re.IGNORECASE,
    ),
    # "Please send / review / share / update ..." (imperative request)
    re.compile(
        r"\bplease\s+(?P<task>(?:send|share|review|update|prepare|draft|finish|check|confirm|book|schedule|call|email)[^.;\n?!]{2,110})",
        re.IGNORECASE,
    ),
    # "Need the deck by Thursday" / "Need you to ..."
    re.compile(
        r"\bneed(?:s|ed)?\s+(?:you to\s+)?(?P<task>[a-z][^.;\n?!]{3,110})",
        re.IGNORECASE,
    ),
    # "TODO: ..." / "Action: ..." / "Follow up: ..."
    re.compile(
        r"\b(?:todo|action item|action|follow[- ]?up)\s*[:\-]\s*(?P<task>[^.;\n?!]{3,140})",
        re.IGNORECASE,
    ),
]

# "X owes me / owes us ..." — someone else owes the user something.
_OWED_PATTERNS = [
    re.compile(
        r"\b(?P<who>[A-Z][a-z]+)\s+(?:owes?|will send|is sending|is supposed to send|has to send)\s+"
        r"(?:me|us)?\s*(?P<task>the [^.;\n?!]{3,100}|[a-z][^.;\n?!]{3,100})",
        re.IGNORECASE,
    ),
]

_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}

_AREA_WORDS = {
    "sales": ["deal", "client", "customer", "pipeline", "proposal", "quote", "contract", "lead"],
    "ops": ["invoice", "expense", "payroll", "vendor", "ops", "operations", "logistics", "shipment"],
    "strategy": ["strategy", "roadmap", "plan", "hiring", "budget", "board", "investor"],
    "product": ["launch", "feature", "bug", "release", "design", "spec", "roadmap"],
    "people": ["interview", "onboard", "review", "1:1", "one-on-one", "feedback"],
}

_PRIORITY_WORDS = {
    Priority.P0: ["urgent", "asap", "as soon as possible", "critical", "blocking", "blocker", "emergency", "immediately", "now!"],
    Priority.P1: ["important", "priority", "soon", "by tomorrow", "by today"],
    Priority.P3: ["whenever", "someday", "low priority", "no rush", "eventually", "nice to have"],
}

_DUE_WORDS = ("today|tomorrow|tonight|friday|monday|tuesday|wednesday|"
              "thursday|saturday|sunday|next week|this week|"
              "end of (?:the )?(?:day|week)|eod|eow")
_TRAILING_DUE_RE = re.compile(
    r"\s+(?:by|before|on|for)\s+(" + _DUE_WORDS + r")\s*$"
    r"|\s+(" + _DUE_WORDS + r")\s*$",
    re.IGNORECASE,
)
_TRAILING_FLUFF_RE = re.compile(
    r"\s+(?:when you get a chance|when you have (?:a moment|time)|"
    r"when you can|as soon as possible|at your earliest convenience)\s*$",
    re.IGNORECASE,
)

_PRONOUN_STARTS = {
    "them", "it", "that", "this", "those", "these",
    "him", "her", "us", "me", "you", "we", "they",
}


def split_trailing_due(title: str, today: Optional[date] = None):
    """Split a trailing due phrase off a task title.

    "send the report by Friday" -> ("send the report", "2026-12-18").
    Returns (title, due_iso); due_iso is "" when nothing trailed."""
    m = _TRAILING_DUE_RE.search(title)
    if not m:
        return title, ""
    due_text = m.group(1) or m.group(2) or ""
    return title[:m.start()].strip(), parse_due(due_text, today)


def strip_trailing_fluff(title: str) -> str:
    return _TRAILING_FLUFF_RE.sub("", title).strip()


def parse_due(due_text: Optional[str], today: Optional[date] = None) -> str:
    """Turn a fuzzy due phrase into an ISO date. "" when unparseable."""
    if not due_text:
        return ""
    today = today or date.today()
    text = due_text.strip().lower()
    if text in ("today", "tonight", "end of the day", "eod"):
        return today.isoformat()
    if text == "tomorrow":
        return (today + timedelta(days=1)).isoformat()
    if text in ("this week", "end of the week", "eow"):
        days_ahead = 4 - today.weekday()  # Friday
        if days_ahead < 0:
            days_ahead += 7
        return (today + timedelta(days=days_ahead)).isoformat()
    if text == "next week":
        return (today + timedelta(days=7)).isoformat()
    if text in _WEEKDAYS:
        target = _WEEKDAYS[text]
        days_ahead = (target - today.weekday()) % 7
        if days_ahead == 0:
            days_ahead = 7  # "Friday" said on a Friday means next Friday
        return (today + timedelta(days=days_ahead)).isoformat()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})$", text)
    if m:
        return text
    return ""


def detect_area(text: str) -> str:
    low = text.lower()
    best, best_hits = "", 0
    for area, words in _AREA_WORDS.items():
        hits = sum(1 for w in words if w in low)
        if hits > best_hits:
            best, best_hits = area, hits
    return best


def detect_priority_hint(text: str) -> Optional[Priority]:
    low = text.lower()
    for prio, words in _PRIORITY_WORDS.items():
        if any(w in low for w in words):
            return prio
    return None


def clean_task(task: str, today: Optional[date] = None):
    """Clean a raw task phrase into (title, due_iso).

    Strips trailing due phrases ("by Friday", bare "today") and filler
    ("when you get a chance"), capitalizes, and rejects junk: titles
    shorter than two words, or starting with a pronoun ("them", "it")."""
    task = strip_trailing_fluff(task.strip())
    title, due = split_trailing_due(task, today)
    title = re.sub(r"\s+", " ", title.strip().strip(" .,:;\"'—-")).strip()
    if title:
        title = title[0].upper() + title[1:]
    if len(title.split()) < 2:
        return "", ""
    if title.split()[0].lower() in _PRONOUN_STARTS:
        return "", ""
    return title, due


def _line_speaker(text: str, pos: int) -> str:
    """Speaker named at the start of the line containing pos, e.g.
    "Ana: I'll send it" -> "Ana"; "You: I promise ..." -> "you"."""
    line_start = text.rfind("\n", 0, pos) + 1
    line = text[line_start:pos].strip()
    m = re.match(r"^([A-Za-z][A-Za-z ]{0,30}):\s*", line)
    if m:
        return m.group(1).strip()
    return ""


def extract_from_item(item: SourceItem, today: Optional[date] = None):
    """Extract (todos, promises) from one source item.

    Returns a list of Todo (status active) and a list of Promise. A
    commitment by the user creates both a Todo (owed_to someone) and a
    Promise record; a request to the user creates a Todo; a statement that
    someone else owes the user something creates a Todo in Monitoring
    plus a Promise with that person as promisor.
    """
    today = today or date.today()
    text = item.text()
    todos: list[Todo] = []
    promises: list[Promise] = []
    seen: set[str] = set()

    def add_todo(title: str, due: str, owner: str, owed_by: str,
                 owed_to: str, reason: str, is_promise: bool = False) -> Optional[Todo]:
        title, split_due = clean_task(title, today)
        if not title:
            return None
        due = due or split_due
        key = fingerprint(title, due, owner, owed_by)
        if key in seen:
            return None
        seen.add(key)
        todo = Todo(
            id="td_" + key,
            title=title,
            due=due,
            owner=owner,
            owed_by=owed_by,
            owed_to=owed_to,
            area=detect_area(text + " " + title),
            source_kind=item.kind,
            source_id=item.source_id,
            source_ref=_source_ref(item),
            reason=reason,
        )
        hint = detect_priority_hint(text + " " + title)
        if hint is not None:
            todo.priority = hint
        todos.append(todo)
        return todo

    sender_first = item.sender.split()[0] if item.sender else ""

    for pattern in _COMMIT_PATTERNS:
        for m in pattern.finditer(text):
            task = m.groupdict().get("task") or ""
            due_text = m.groupdict().get("due") or ""
            due = parse_due(due_text, today)
            who = (m.groupdict().get("who") or "").strip()
            task_low = task.lower()
            if task_low.startswith("you ") or task_low.startswith("me "):
                continue
            # Speaker attribution: in meeting notes a line like
            # "Ana: I'll send it" or "You: I promise ..." names who spoke.
            line_speaker = _line_speaker(text, m.start())
            speaker = line_speaker or sender_first
            if line_speaker.lower() == "you":
                speaker = ""  # the user speaking
            is_owed = bool(who) and "owe" in pattern.pattern
            if pattern is _COMMIT_PATTERNS[3] or pattern is _COMMIT_PATTERNS[4] or pattern is _COMMIT_PATTERNS[5] or pattern is _COMMIT_PATTERNS[6]:
                # request directed at the user
                todo = add_todo(task, due, owner="", owed_by="",
                                owed_to=sender_first, reason="Requested in " + _source_label(item))
            elif is_owed:
                todo = add_todo(task, due, owner="", owed_by=speaker,
                                owed_to="", reason="You are owed this — " + _source_label(item))
                if todo is not None:
                    promises.append(Promise(
                        id="pr_" + fingerprint(todo.id, "owed"),
                        text=todo.title, promisor=speaker, promisee="you",
                        due=todo.due, todo_id=todo.id, source_ref=todo.source_ref,
                    ))
            else:
                # commitment by the speaker (usually the user)
                todo = add_todo(task, due, owner=speaker, owed_by="",
                                owed_to="", reason="Commitment made in " + _source_label(item),
                                is_promise=True)
                if todo is not None:
                    promises.append(Promise(
                        id="pr_" + fingerprint(todo.id, "made"),
                        text=todo.title, promisor=speaker, promisee="",
                        due=todo.due, todo_id=todo.id, source_ref=todo.source_ref,
                    ))

    for pattern in _OWED_PATTERNS:
        for m in pattern.finditer(text):
            who = (m.group("who") or "").strip()
            task = m.group("task") or ""
            todo = add_todo(task, "", owner="", owed_by=who, owed_to="",
                            reason=f"{who} owes this — " + _source_label(item),
                            is_promise=True)
            if todo is not None:
                promises.append(Promise(
                    id="pr_" + fingerprint(todo.id, "owed2"),
                    text=todo.title, promisor=who, promisee="you",
                    due="", todo_id=todo.id, source_ref=todo.source_ref,
                ))

    return todos, promises


def _source_label(item: SourceItem) -> str:
    return {"email": "email", "slack": "Slack", "notes": "meeting notes",
            "calendar": "calendar", "manual": "a note"}[item.kind.value]


def _source_ref(item: SourceItem) -> str:
    who = item.sender or "unknown"
    where = item.thread or _source_label(item)
    return f"{where} — {who}"
