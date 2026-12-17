"""Native meeting-notes parsers: Granola, Fireflies, Fathom.

Two paths, matching the rest of Keepword (free by default, bring your
own account for the paid bits):

FREE PATH — export files (no account, no key, no network):
  ``parse_granola_export`` / ``parse_fireflies_export`` /
  ``parse_fathom_export`` (and the ``parse_notes_export`` dispatcher)
  read a file the user exported from the service and convert it to the
  same SourceItem shape ``import_notes_file`` produces. ``ingest.py``
  auto-detects these formats, so dropping an export into the notes
  folder just works.

BRING-YOUR-OWN-ACCOUNT PATH — native APIs (user's own key, read-only):
  ``GranolaApiConnector`` (public-api.granola.ai — needs a Granola
  Business-plan API key), ``FirefliesApiConnector`` (api.fireflies.ai
  GraphQL — key from the user's own Fireflies account), and
  ``FathomApiConnector`` (api.fathom.video — key from the user's own
  Fathom account; which plans can create API keys is Fathom's call).
  Tokens come from environment variables only and are never stored.
  Nothing here sends, deletes, or modifies anything in the service.

FORMAT NOTES (researched from public docs/examples, 16 Dec 2026):
  Granola's official API (docs.granola.ai) returns notes as
  {"id": "not_...", "title", "created_at", "summary": <ProseMirror
  JSON>, "transcript": [{"speaker": {"name", "source"}, "text",
  "start_time"}]}; its Markdown export carries YAML frontmatter
  (id, timestamps, tags) and the AI notes as Markdown. The bulk JSON
  export shape is not publicly documented, so the parser accepts the
  documented API shape plus the common {"notes": [...]} /
  {"documents": [...]} wrappers and says so.
  Fireflies' GraphQL API returns transcripts as {"id", "title",
  "date", "sentences": [{"speaker_name", "text", "start_time"}],
  "summary": {"overview", "action_items", "keywords", "outline"}};
  its per-meeting JSON download shape is not publicly documented, so
  the parser accepts the GraphQL shape plus the obvious download
  variants ({"transcript": [...]}, {"transcript": "flat text"}).
  Fathom's API (api.fathom.video/external/v1) returns meetings as
  {"recording_id", "title", "created_at", "calendar_invitees",
  "default_summary": {"markdown_formatted"}, "action_items":
  [{"description", "assignee", "completed"}], "transcript":
  [{"speaker", "text", "timestamp"}]}; Fathom has no direct transcript
  download (Copy Transcript only), so its Markdown parser reads the
  common exporter layout (metadata table, AI Summary, Action Items,
  Transcript sections).
  Every parser is defensive: unknown extra fields are ignored, and a
  file that matches no known shape is left for the generic importer.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Optional

from .models import SourceItem, SourceKind

__all__ = [
    "detect_notes_format",
    "parse_notes_export",
    "parse_granola_export",
    "parse_fireflies_export",
    "parse_fathom_export",
    "GranolaApiConnector",
    "FirefliesApiConnector",
    "FathomApiConnector",
]

_SPEAKER_LINE = re.compile(
    r"^(?P<speaker>[^:\[\]\n]{1,60})\s*(?:\[(?P<ts>[0-9:]+)\])?\s*:\s*(?P<text>.+)$")
_TIMESTAMP_LINE = re.compile(r"^\[(?P<ts>[0-9:]+)\]\s*(?P<text>.+)$")


# ------------------------------------------------------------ helpers
def _flatten_prosemirror(node) -> str:
    """Flatten Granola's ProseMirror summary JSON to plain text."""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "\n".join(
            t for t in (_flatten_prosemirror(c) for c in node) if t)
    if isinstance(node, dict):
        if "text" in node and isinstance(node["text"], str):
            return node["text"]
        if "content" in node:
            sep = "\n" if node.get("type") in (
                "paragraph", "heading", "bullet_list", "ordered_list",
                "list_item", "doc") else " "
            return sep.join(
                t for t in (_flatten_prosemirror(c)
                            for c in node["content"]) if t)
        return ""
    return ""


def _speaker_lines(segments) -> list[str]:
    """Render transcript segments (dicts with speaker + text) as
    "Speaker: text" lines, tolerating every common field spelling."""
    lines: list[str] = []
    for seg in segments or []:
        if isinstance(seg, str):
            lines.append(seg)
            continue
        if not isinstance(seg, dict):
            continue
        text = seg.get("text") or seg.get("content") or ""
        if not text:
            continue
        speaker = (seg.get("speaker") or seg.get("speaker_name")
                   or seg.get("name") or "")
        if isinstance(speaker, dict):
            speaker = speaker.get("name", "") or speaker.get("displayName", "")
        speaker = str(speaker).strip()
        ts = seg.get("timestamp") or seg.get("start_time") or ""
        if ts != "" and isinstance(ts, (int, float)):
            ts = _seconds_to_mmss(ts)
        prefix = f"{speaker} [{ts}]: " if speaker and ts else (
            f"{speaker}: " if speaker else "")
        lines.append(prefix + str(text).strip())
    return lines


def _seconds_to_mmss(seconds) -> str:
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return str(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _summary_text(summary) -> str:
    """Flatten a summary in any of the three vendors' shapes to text."""
    if not summary:
        return ""
    if isinstance(summary, str):
        return summary.strip()
    if isinstance(summary, dict):
        if "markdown_formatted" in summary:  # Fathom
            return str(summary["markdown_formatted"]).strip()
        if "type" in summary or "content" in summary:  # ProseMirror
            return _flatten_prosemirror(summary).strip()
        parts: list[str] = []
        for key in ("overview", "summary", "text"):
            if summary.get(key):
                parts.append(str(summary[key]).strip())
        for key in ("keywords", "topics"):
            vals = summary.get(key) or []
            if vals:
                parts.append("Keywords: " + ", ".join(str(v) for v in vals))
        outline = summary.get("outline") or []
        for entry in outline:
            if isinstance(entry, str):
                parts.append(entry)
            elif isinstance(entry, dict):
                parts.append(str(entry.get("title") or entry.get("text") or ""))
        actions = summary.get("action_items") or summary.get("actionItems") or []
        parts.extend(_action_item_lines(actions))
        return "\n".join(p for p in parts if p)
    return ""


def _action_item_lines(actions) -> list[str]:
    lines: list[str] = []
    for a in actions or []:
        if isinstance(a, str):
            lines.append(f"- {a}")
        elif isinstance(a, dict):
            text = a.get("description") or a.get("text") or a.get("title") or ""
            if not text:
                continue
            assignee = a.get("assignee") or ""
            if isinstance(assignee, dict):
                assignee = assignee.get("name", "") or ""
            done = a.get("completed") or a.get("is_completed")
            mark = "[x]" if done else "[ ]"
            suffix = f" ({assignee})" if assignee else ""
            lines.append(f"- {mark} {text}{suffix}")
    return lines


def _make_item(vendor: str, ident: str, title: str, sender: str,
               body: str, date: str) -> SourceItem:
    return SourceItem(
        kind=SourceKind.NOTES,
        source_id=f"{vendor}:{ident}",
        sender=sender or "",
        subject=title or "",
        body=body.strip(),
        received_at=str(date or ""),
        thread=title or vendor,
    )


def _load_json_or_text(path: Path):
    """Return (parsed JSON or None, raw text) for a notes file."""
    text = path.read_text(encoding="utf-8")
    data = None
    if path.suffix.lower() == ".json" or text.lstrip().startswith(("{", "[")):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
    return data, text


# ---------------------------------------------------------- detection
def detect_notes_format(path: str | Path) -> Optional[str]:
    """Sniff a file and return "granola", "fireflies", "fathom", or
    None when it matches no native export shape (the generic importer
    then handles it). Never raises on unreadable content."""
    path = Path(path)
    try:
        data, text = _load_json_or_text(path)
    except (OSError, UnicodeDecodeError):
        return None
    if data is not None:
        return _detect_json_format(data)
    head = text[:4000].lower()
    if "granola" in head or re.search(r"(?m)^id:\s*not_", text[:2000]):
        return "granola"
    if "fathom" in head or "fathom.video" in head:
        return "fathom"
    if "fireflies" in head:
        return "fireflies"
    # Speaker-timestamped transcript with a vendor-neutral heading is
    # not enough to claim a vendor — leave it to the generic importer.
    return None


def _detect_json_format(data) -> Optional[str]:
    items: list = []
    if isinstance(data, dict):
        if "notes" in data and isinstance(data["notes"], list):
            items = data["notes"]
            if items and _looks_like_granola(items[0]):
                return "granola"
        if "documents" in data and isinstance(data["documents"], list):
            items = data["documents"]
            if items and _looks_like_granola(items[0]):
                return "granola"
        if "meetings" in data and isinstance(data["meetings"], list):
            return "fathom"
        if "transcripts" in data and isinstance(data["transcripts"], list):
            return "fireflies"
        if isinstance(data.get("data"), dict):
            return _detect_json_format(data["data"])
        items = [data]
    elif isinstance(data, list):
        items = data
    for item in items:
        if not isinstance(item, dict):
            continue
        if _looks_like_granola(item):
            return "granola"
        if _looks_like_fathom(item):
            return "fathom"
        if _looks_like_fireflies(item):
            return "fireflies"
    return None


def _looks_like_granola(item: dict) -> bool:
    """Granola's telltales: a not_ id, a ProseMirror summary dict, or
    transcript items whose speaker is a {"name", "source"} dict.
    Deliberately strict — a Fireflies download (title + transcript)
    must not match here."""
    note_id = str(item.get("id", ""))
    if note_id.startswith("not_"):
        return True
    summary = item.get("summary")
    if isinstance(summary, dict) and ("type" in summary or "content" in summary):
        return True
    transcript = item.get("transcript")
    if isinstance(transcript, list) and transcript and isinstance(
            transcript[0], dict) and isinstance(
            transcript[0].get("speaker"), dict):
        return True
    return False


def _looks_like_fathom(item: dict) -> bool:
    return ("recording_id" in item or "default_summary" in item
            or ("meeting_title" in item and "transcript" in item))


def _looks_like_fireflies(item: dict) -> bool:
    if "sentences" in item:
        return True
    transcript = item.get("transcript")
    if isinstance(transcript, list) and transcript and isinstance(
            transcript[0], dict) and "speaker_name" in transcript[0]:
        return True
    return "summary" in item and "transcript" in item and "date" in item


# ---------------------------------------------------------- Granola
def parse_granola_export(path_or_data) -> list[SourceItem]:
    """Parse a Granola export: a JSON file in the official API shape
    (single note, {"notes": [...]}, or {"documents": [...]}), or a
    Markdown export (YAML frontmatter + AI notes, optional Transcript
    section). Returns one SourceItem per meeting."""
    data, text = _coerce_input(path_or_data)
    notes: list[dict] = []
    if data is not None:
        notes = _granola_notes_from_json(data)
    else:
        notes = [_granola_note_from_markdown(text)]
    items: list[SourceItem] = []
    for note in notes:
        if not isinstance(note, dict):
            continue
        title = str(note.get("title", "") or "")
        note_id = str(note.get("id", "") or title)
        date = str(note.get("created_at", "") or note.get("date", "")
                   or note.get("meeting_at", "") or "")
        owner = note.get("owner", {}) or {}
        sender = owner.get("name", "") if isinstance(owner, dict) else ""
        summary = _summary_text(note.get("summary"))
        transcript = note.get("transcript")
        if isinstance(transcript, dict):
            transcript = transcript.get("items") or transcript.get("segments")
        body_parts = [summary]
        lines = _speaker_lines(transcript)
        if lines:
            body_parts.append("Transcript:\n" + "\n".join(lines))
        items.append(_make_item("granola", note_id, title, sender,
                                "\n\n".join(p for p in body_parts if p), date))
    return items


def _granola_notes_from_json(data) -> list[dict]:
    if isinstance(data, dict):
        for key in ("notes", "documents"):
            if isinstance(data.get(key), list):
                return [d for d in data[key] if isinstance(d, dict)]
        return [data]
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    return []


def _granola_note_from_markdown(text: str) -> dict:
    """Markdown export: YAML frontmatter (id, created_at, title) then
    the AI notes; a "## Transcript" section is split off."""
    front: dict[str, str] = {}
    body = text
    m = re.match(r"(?s)^---\n(.*?)\n---\n?(.*)$", text)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                front[k.strip().lower()] = v.strip().strip("\"'")
        body = m.group(2)
    title = front.get("title", "")
    if not title:
        hm = re.search(r"(?m)^#\s+(.+)$", body)
        title = hm.group(1).strip() if hm else ""
    # Drop a leading "# <title>" heading: it is the title, not content.
    body = re.sub(r"(?m)^#\s+" + re.escape(title) + r"\s*\n", "", body,
                  count=1) if title else body
    transcript_lines: list[str] = []
    tm = re.search(r"(?mi)^#{1,3}\s+transcript\s*\n(.*)$", body, re.DOTALL)
    if tm:
        notes_body, transcript_body = body[:tm.start()], tm.group(1)
        transcript_lines = _parse_speaker_text(transcript_body)
        body = notes_body
    note = {"id": front.get("id", title), "title": title,
            "created_at": front.get("created_at", front.get("date", "")),
            "summary": body.strip()}
    if transcript_lines:
        note["transcript"] = [{"speaker": "", "text": line}
                              for line in transcript_lines]
    return note


def _parse_speaker_text(text: str) -> list[str]:
    """Parse "Speaker [MM:SS]: text" / "Speaker: text" transcript lines
    into "Speaker: text" lines (timestamps are kept in the line)."""
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _SPEAKER_LINE.match(line)
        if m:
            ts = m.group("ts")
            speaker = m.group("speaker").strip()
            prefix = f"{speaker} [{ts}]: " if ts else f"{speaker}: "
            lines.append(prefix + m.group("text").strip())
        else:
            m2 = _TIMESTAMP_LINE.match(line)
            lines.append(m2.group("text").strip() if m2 else line)
    return lines


# -------------------------------------------------------- Fireflies
def parse_fireflies_export(path_or_data) -> list[SourceItem]:
    """Parse a Fireflies export: a JSON file in the GraphQL transcript
    shape (single transcript, {"transcripts": [...]}, or
    {"data": {"transcripts": [...]}}), a per-meeting JSON download
    ({"transcript": [...]} or {"transcript": "flat text"}), or a
    Markdown/text transcript download ("Speaker [HH:MM:SS]: text"
    lines). One SourceItem per meeting."""
    data, text = _coerce_input(path_or_data)
    meetings: list[dict] = []
    if data is not None:
        meetings = _fireflies_meetings_from_json(data)
    else:
        meetings = [_fireflies_meeting_from_text(text)]
    items: list[SourceItem] = []
    for mtg in meetings:
        if not isinstance(mtg, dict):
            continue
        title = str(mtg.get("title", "") or "")
        ident = str(mtg.get("id", "") or title)
        date = str(mtg.get("date", "") or mtg.get("created_at", "") or "")
        attendees = mtg.get("attendees") or []
        sender = ""
        if attendees and isinstance(attendees[0], dict):
            sender = attendees[0].get("name", "") or attendees[0].get("email", "")
        summary = _summary_text(mtg.get("summary"))
        transcript = mtg.get("transcript") or mtg.get("sentences") or []
        if isinstance(transcript, str):
            lines = _parse_speaker_text(transcript)
        else:
            lines = _speaker_lines(transcript)
        body_parts = [summary]
        if lines:
            body_parts.append("Transcript:\n" + "\n".join(lines))
        items.append(_make_item("fireflies", ident, title, sender,
                                "\n\n".join(p for p in body_parts if p), date))
    return items


def _fireflies_meetings_from_json(data) -> list[dict]:
    if isinstance(data, dict):
        if isinstance(data.get("data"), dict):
            return _fireflies_meetings_from_json(data["data"])
        for key in ("transcripts", "meetings"):
            if isinstance(data.get(key), list):
                return [d for d in data[key] if isinstance(d, dict)]
        return [data]
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    return []


def _fireflies_meeting_from_text(text: str) -> dict:
    """Markdown/text download: first non-empty line is the title, the
    rest is a speaker-labelled transcript."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    title = ""
    rest = text
    if lines:
        first = lines[0].strip()
        if not _SPEAKER_LINE.match(first) and "fireflies" not in first.lower():
            title = first.lstrip("# ").strip()
            rest = "\n".join(text.splitlines()[1:])
    return {"title": title, "transcript": _parse_speaker_text(rest)}


# ----------------------------------------------------------- Fathom
def parse_fathom_export(path_or_data) -> list[SourceItem]:
    """Parse a Fathom export: a JSON file in the API shape (single
    meeting, {"meetings": [...]}, or {"items": [...]}), or a Markdown
    export (metadata table, AI Summary, Action Items, Transcript
    sections). One SourceItem per meeting."""
    data, text = _coerce_input(path_or_data)
    meetings: list[dict] = []
    if data is not None:
        meetings = _fathom_meetings_from_json(data)
    else:
        meetings = [_fathom_meeting_from_markdown(text)]
    items: list[SourceItem] = []
    for mtg in meetings:
        if not isinstance(mtg, dict):
            continue
        title = str(mtg.get("title", "") or mtg.get("meeting_title", "") or "")
        ident = str(mtg.get("recording_id", "") or mtg.get("id", "") or title)
        date = str(mtg.get("created_at", "")
                   or mtg.get("recording_start_time", "")
                   or mtg.get("scheduled_start_time", "")
                   or mtg.get("date", "") or "")
        recorded_by = mtg.get("recorded_by", {}) or {}
        sender = recorded_by.get("name", "") if isinstance(recorded_by, dict) else ""
        if not sender:
            invitees = mtg.get("calendar_invitees") or []
            if invitees and isinstance(invitees[0], dict):
                sender = invitees[0].get("name", "")
        summary = _summary_text(mtg.get("default_summary") or mtg.get("summary"))
        body_parts = [summary]
        actions = _action_item_lines(mtg.get("action_items") or [])
        if actions:
            body_parts.append("Action items:\n" + "\n".join(actions))
        transcript = mtg.get("transcript") or []
        if isinstance(transcript, str):
            lines = _parse_speaker_text(transcript)
        else:
            lines = _speaker_lines(transcript)
        if lines:
            body_parts.append("Transcript:\n" + "\n".join(lines))
        items.append(_make_item("fathom", ident, title, sender,
                                "\n\n".join(p for p in body_parts if p), date))
    return items


def _fathom_meetings_from_json(data) -> list[dict]:
    if isinstance(data, dict):
        for key in ("meetings", "items"):
            if isinstance(data.get(key), list):
                return [d for d in data[key] if isinstance(d, dict)]
        return [data]
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    return []


def _fathom_meeting_from_markdown(text: str) -> dict:
    """Markdown export: title, a | Field | Value | details table, then
    ## AI Summary / ## Action Items / ## Transcript sections."""
    title = ""
    hm = re.search(r"(?m)^#\s+(.+)$", text)
    if hm:
        title = hm.group(1).strip()
    date = ""
    dm = re.search(r"(?mi)^\|\s*date\s*\|\s*([^|]+)\|", text)
    if dm:
        date = dm.group(1).strip()
    sections: dict[str, str] = {}
    for m in re.finditer(r"(?m)^#{1,3}\s+(.+?)\s*\n(.*?)(?=^#{1,3}\s+|\Z)",
                         text, re.DOTALL):
        sections[m.group(1).strip().lower()] = m.group(2).strip()
    summary = ""
    for key in ("ai summary", "summary"):
        if key in sections:
            summary = sections[key]
            break
    actions: list[str] = []
    for key in ("action items", "action item"):
        if key in sections:
            for line in sections[key].splitlines():
                line = line.strip().lstrip("-*• ").strip()
                if line:
                    actions.append(line)
            break
    transcript = sections.get("transcript", sections.get("full transcript", ""))
    meeting: dict = {"title": title, "created_at": date, "summary": summary}
    if actions:
        meeting["action_items"] = [{"description": a} for a in actions]
    if transcript:
        meeting["transcript"] = _parse_speaker_text(transcript)
    return meeting


# --------------------------------------------------------- dispatcher
def _coerce_input(path_or_data):
    """Accept a file path, a JSON string, or already-parsed data and
    return (parsed JSON or None, raw text)."""
    if isinstance(path_or_data, (dict, list)):
        return path_or_data, ""
    if isinstance(path_or_data, str) and path_or_data.lstrip().startswith(("{", "[")):
        try:
            return json.loads(path_or_data), path_or_data
        except json.JSONDecodeError:
            return None, path_or_data
    path = Path(path_or_data)
    return _load_json_or_text(path)


def parse_notes_export(path: str | Path) -> list[SourceItem]:
    """Detect a Granola / Fireflies / Fathom export file and parse it.
    Raises ValueError when the file matches no known native format —
    callers fall back to the generic importer in that case."""
    fmt = detect_notes_format(path)
    if fmt == "granola":
        return parse_granola_export(path)
    if fmt == "fireflies":
        return parse_fireflies_export(path)
    if fmt == "fathom":
        return parse_fathom_export(path)
    raise ValueError(
        f"Not a Granola, Fireflies, or Fathom export: {path}")


# --------------------------------------------------- API connectors
def _graph_get(url: str, token: str, urlopen, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + token, "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if isinstance(data, dict) and "error" in data:
        raise ValueError("API error: "
                         + str(data["error"].get("message", data["error"])))
    return data


class GranolaApiConnector:
    """Read-only Granola via the official API
    (https://public-api.granola.ai/v1). Personal API key from
    KEEPWORD_GRANOLA_API_KEY only — the user's own key, never stored.
    Note: Granola API keys need a Business plan; without one, parse a
    Granola export file instead (the free path)."""

    BASE = "https://public-api.granola.ai/v1"

    def __init__(self, api_key: Optional[str] = None, limit: int = 20,
                 urlopen=None):
        self.api_key = api_key or os.environ.get("KEEPWORD_GRANOLA_API_KEY", "")
        self.limit = limit
        self._urlopen = urlopen or urllib.request.urlopen

    def configured(self) -> bool:
        return bool(self.api_key)

    def fetch(self) -> list[SourceItem]:
        if not self.configured():
            raise ValueError(
                "Granola API not configured: set KEEPWORD_GRANOLA_API_KEY "
                "to a personal API key from your own Granola account "
                "(Business plan). Or export notes to a file and import "
                "that instead — no key needed.")
        data = _graph_get(f"{self.BASE}/notes?limit={self.limit}",
                          self.api_key, self._urlopen)
        notes = data.get("notes", [])
        # The list response carries summaries; fetch each note for its
        # transcript (413 means "too large" — fall back to the
        # transcript endpoint, else keep the note without it).
        full: list[dict] = []
        for note in notes:
            note_id = note.get("id", "")
            try:
                detail = _graph_get(f"{self.BASE}/notes/{note_id}",
                                    self.api_key, self._urlopen)
                full.append(detail)
            except ValueError as exc:
                if "TRANSCRIPT_TOO_LARGE" in str(exc):
                    try:
                        tr = _graph_get(
                            f"{self.BASE}/notes/{note_id}/transcript",
                            self.api_key, self._urlopen)
                        note = dict(note, transcript=tr.get("transcript")
                                    or tr.get("items") or [])
                    except ValueError:
                        pass
                    full.append(note)
                else:
                    full.append(note)
            except Exception:
                full.append(note)
        return parse_granola_export(full)


class FirefliesApiConnector:
    """Read-only Fireflies via the GraphQL API
    (https://api.fireflies.ai/graphql). API key from
    KEEPWORD_FIREFLIES_API_KEY only — the user's own key, never stored.
    Fireflies issues API keys on free accounts too; per-meeting
    downloads need Pro, but the API path works with the user's key."""

    ENDPOINT = "https://api.fireflies.ai/graphql"
    QUERY = ("query Transcripts($limit: Int) { transcripts(limit: $limit) "
             "{ id title date duration attendees { name email } "
             "sentences { speaker_name text start_time } "
             "summary { overview keywords action_items outline } } }")

    def __init__(self, api_key: Optional[str] = None, limit: int = 20,
                 urlopen=None):
        self.api_key = api_key or os.environ.get("KEEPWORD_FIREFLIES_API_KEY", "")
        self.limit = limit
        self._urlopen = urlopen or urllib.request.urlopen

    def configured(self) -> bool:
        return bool(self.api_key)

    def fetch(self) -> list[SourceItem]:
        if not self.configured():
            raise ValueError(
                "Fireflies API not configured: set "
                "KEEPWORD_FIREFLIES_API_KEY to an API key from your own "
                "Fireflies account. Or export transcripts to files and "
                "import those instead — no key needed.")
        payload = json.dumps({"query": self.QUERY,
                              "variables": {"limit": self.limit}}).encode("utf-8")
        req = urllib.request.Request(
            self.ENDPOINT, data=payload,
            headers={"Authorization": "Bearer " + self.api_key,
                     "Content-Type": "application/json",
                     "Accept": "application/json"})
        with self._urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("errors"):
            raise ValueError(
                "Fireflies API error: "
                + str(data["errors"][0].get("message", data["errors"][0])))
        return parse_fireflies_export(data)


class FathomApiConnector:
    """Read-only Fathom via the API
    (https://api.fathom.video/external/v1). API key from
    KEEPWORD_FATHOM_API_KEY only — the user's own key, never stored.
    Which Fathom plans can create API keys is Fathom's call; without
    one, use a Fathom Markdown export file instead (the free path)."""

    BASE = "https://api.fathom.video/external/v1"

    def __init__(self, api_key: Optional[str] = None, limit: int = 20,
                 urlopen=None):
        self.api_key = api_key or os.environ.get("KEEPWORD_FATHOM_API_KEY", "")
        self.limit = limit
        self._urlopen = urlopen or urllib.request.urlopen

    def configured(self) -> bool:
        return bool(self.api_key)

    def fetch(self) -> list[SourceItem]:
        if not self.configured():
            raise ValueError(
                "Fathom API not configured: set KEEPWORD_FATHOM_API_KEY to "
                "an API key from your own Fathom account. Or export "
                "meetings to Markdown files and import those instead — "
                "no key needed.")
        data = _graph_get(
            f"{self.BASE}/meetings?limit={self.limit}"
            "&include_summary=true&include_transcript=true"
            "&include_action_items=true",
            self.api_key, self._urlopen)
        return parse_fathom_export(data)
