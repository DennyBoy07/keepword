"""Local style learning — drafts "in your voice".

Bond drafts follow-ups in the user's voice from what it has learned
about them. Keepword does the same thing, free and entirely on the
user's own machine:

- Learning reads ONLY the user's own sent mail / drafts (text the user
  passes in — Keepword never fetches mail by itself for this).
- The learned profile is stored locally in ~/.keepword/style.json and
  is never sent anywhere, to any provider, in any form.
- What is learned: greeting / closing patterns, sentence length,
  common phrases, and formality markers (contractions, thanks, "!" use).
- ``apply_style`` then adjusts a template draft (or a model draft) to
  those patterns: the greeting the user actually uses, the sign-off
  they actually use. It never invents content.

No model is needed for any of this — it is counting, not inference.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

# Greetings / closings recognised at the start / end of a message. The
# lists are deliberately short: only the common ones are counted, so a
# one-off oddity does not become "your voice".
GREETINGS = (
    "hi", "hey", "hello", "dear", "good morning", "good afternoon",
    "good evening", "morning", "afternoon",
)
CLOSINGS = (
    "thanks so much", "many thanks", "thank you so much", "thank you",
    "thanks", "cheers", "best regards", "kind regards", "best",
    "regards", "warm regards", "talk soon", "let me know",
)

_GREETING_RE = re.compile(
    r"^\s*(?:" + "|".join(re.escape(g) for g in GREETINGS) + r")\b",
    re.IGNORECASE,
)
_CLOSING_RE = re.compile(
    r"(?:" + "|".join(re.escape(c) for c in CLOSINGS) + r")[,.!]*\s*$",
    re.IGNORECASE,
)
_SENTENCE_RE = re.compile(r"[^.!?]+[.!?]+|[^.!?]+$")
_WORD_RE = re.compile(r"[a-zA-Z']+")
_CONTRACTION_RE = re.compile(
    r"\b\w+(?:n't|'re|'ve|'ll|'d|'s|'m)\b", re.IGNORECASE)
_STOPWORDS = frozenset(
    "i you he she it we they me him her us them my your his its our their "
    "the a an and or but if then so as at by for of on in to with from about "
    "is am are was were be been being have has had do does did will would "
    "can could should may might just not no yes very really please get got "
    "this that these those there here when where what which who whom how why "
    "all any some none more most other another each every both either "
    "neither only own same such than too".split())


def default_style_path() -> Path:
    """Where the learned style lives. Override with KEEPWORD_STYLE_PATH."""
    override = os.environ.get("KEEPWORD_STYLE_PATH", "")
    if override:
        return Path(override)
    return Path.home() / ".keepword" / "style.json"


@dataclass
class StyleProfile:
    """What Keepword has learned about how the user writes."""

    samples: int = 0  # messages learned from
    greetings: dict[str, int] = field(default_factory=dict)
    closings: dict[str, int] = field(default_factory=dict)
    common_phrases: dict[str, int] = field(default_factory=dict)
    avg_sentence_words: float = 0.0
    avg_words_per_message: float = 0.0
    contraction_rate: float = 0.0  # contractions per 100 words
    exclamation_rate: float = 0.0  # sentences ending in "!" per 100
    thanks_rate: float = 0.0  # messages containing thanks / thank you
    question_rate: float = 0.0  # sentences ending in "?" per 100
    formality: str = "neutral"  # casual | neutral | formal

    # ------------------------------------------------------------ derived
    @property
    def top_greeting(self) -> str:
        return _top(self.greetings)

    @property
    def top_closing(self) -> str:
        return _top(self.closings)

    @property
    def top_phrases(self) -> list[str]:
        return [p for p, _ in Counter(self.common_phrases).most_common(5)]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "StyleProfile":
        return cls(
            samples=int(d.get("samples", 0)),
            greetings=dict(d.get("greetings", {})),
            closings=dict(d.get("closings", {})),
            common_phrases=dict(d.get("common_phrases", {})),
            avg_sentence_words=float(d.get("avg_sentence_words", 0.0)),
            avg_words_per_message=float(d.get("avg_words_per_message", 0.0)),
            contraction_rate=float(d.get("contraction_rate", 0.0)),
            exclamation_rate=float(d.get("exclamation_rate", 0.0)),
            thanks_rate=float(d.get("thanks_rate", 0.0)),
            question_rate=float(d.get("question_rate", 0.0)),
            formality=str(d.get("formality", "neutral")),
        )


def _top(counts: dict[str, int]) -> str:
    if not counts:
        return ""
    return Counter(counts).most_common(1)[0][0]


# ------------------------------------------------------------------ learning
def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_RE.findall(text) if s.strip()]


def _greeting_of(text: str) -> str:
    first = text.strip().splitlines()[0] if text.strip() else ""
    m = _GREETING_RE.match(first)
    if not m:
        return ""
    return m.group(0).strip().lower()


def _closing_of(text: str) -> str:
    last = text.strip().splitlines()[-1] if text.strip() else ""
    m = _CLOSING_RE.search(last)
    if not m:
        return ""
    return m.group(0).strip(" ,.!").lower()


def _phrases(words: list[str]) -> Counter:
    """Count 3- and 4-word phrases that carry at least one content word."""
    found: Counter = Counter()
    for n in (3, 4):
        for i in range(len(words) - n + 1):
            gram = words[i:i + n]
            if all(w in _STOPWORDS for w in gram):
                continue
            found[" ".join(gram)] += 1
    return found


def learn_style(texts: list[str]) -> StyleProfile:
    """Learn a style profile from the user's own sent-mail / draft texts.

    Pure function: no I/O, no network. Empty input gives an empty
    profile (samples 0), which ``apply_style`` treats as "no style".
    """
    texts = [t for t in texts if t and t.strip()]
    if not texts:
        return StyleProfile()
    greetings: Counter = Counter()
    closings: Counter = Counter()
    phrases: Counter = Counter()
    sent_words: list[int] = []
    total_words = 0
    contractions = 0
    exclamations = 0
    questions = 0
    sentences = 0
    thanked = 0
    for text in texts:
        g = _greeting_of(text)
        if g:
            greetings[g] += 1
        c = _closing_of(text)
        if c:
            closings[c] += 1
        words = [w.lower() for w in _WORD_RE.findall(text)]
        total_words += len(words)
        phrases.update(_phrases(words))
        contractions += len(_CONTRACTION_RE.findall(text))
        if re.search(r"\b(thanks|thank you)\b", text, re.IGNORECASE):
            thanked += 1
        for s in _sentences(text):
            sentences += 1
            sent_words.append(len(_WORD_RE.findall(s)))
            if s.endswith("!"):
                exclamations += 1
            elif s.endswith("?"):
                questions += 1
    profile = StyleProfile(
        samples=len(texts),
        greetings=dict(greetings),
        closings=dict(closings),
        common_phrases=dict(phrases.most_common(20)),
        avg_sentence_words=(
            sum(sent_words) / len(sent_words) if sent_words else 0.0),
        avg_words_per_message=total_words / len(texts),
        contraction_rate=(100.0 * contractions / total_words
                          if total_words else 0.0),
        exclamation_rate=(100.0 * exclamations / sentences
                          if sentences else 0.0),
        thanks_rate=thanked / len(texts),
        question_rate=(100.0 * questions / sentences if sentences else 0.0),
    )
    profile.formality = _formality(profile)
    return profile


def _formality(profile: StyleProfile) -> str:
    """Casual / neutral / formal, from the markers actually observed."""
    formal_closings = sum(
        profile.closings.get(c, 0)
        for c in ("best regards", "kind regards", "regards", "warm regards"))
    casual_closings = sum(
        profile.closings.get(c, 0) for c in ("cheers", "talk soon"))
    casual_greetings = sum(
        profile.greetings.get(g, 0) for g in ("hey", "hi"))
    formal_greetings = sum(
        profile.greetings.get(g, 0)
        for g in ("dear", "good morning", "good afternoon", "good evening"))
    score = 0
    score += formal_closings - casual_closings
    score += formal_greetings - casual_greetings
    if profile.contraction_rate >= 2.0:
        score -= 1
    if profile.contraction_rate <= 0.5 and profile.samples >= 3:
        score += 1
    if score >= 2:
        return "formal"
    if score <= -2:
        return "casual"
    return "neutral"


def merge_styles(a: StyleProfile, b: StyleProfile) -> StyleProfile:
    """Combine two profiles, weighting the averages by sample count."""
    if a.samples == 0:
        return b
    if b.samples == 0:
        return a
    total = a.samples + b.samples

    def _weighted(x: float, y: float) -> float:
        return (x * a.samples + y * b.samples) / total

    merged = StyleProfile(
        samples=total,
        greetings=dict(Counter(a.greetings) + Counter(b.greetings)),
        closings=dict(Counter(a.closings) + Counter(b.closings)),
        common_phrases=dict(
            (Counter(a.common_phrases) + Counter(b.common_phrases))
            .most_common(20)),
        avg_sentence_words=_weighted(
            a.avg_sentence_words, b.avg_sentence_words),
        avg_words_per_message=_weighted(
            a.avg_words_per_message, b.avg_words_per_message),
        contraction_rate=_weighted(a.contraction_rate, b.contraction_rate),
        exclamation_rate=_weighted(a.exclamation_rate, b.exclamation_rate),
        thanks_rate=_weighted(a.thanks_rate, b.thanks_rate),
        question_rate=_weighted(a.question_rate, b.question_rate),
    )
    merged.formality = _formality(merged)
    return merged


# ---------------------------------------------------------------------- I/O
def load_style(path: str | Path | None = None) -> StyleProfile:
    """Load the stored profile; an empty one when nothing is stored yet
    (or the file is unreadable — a corrupt style file never breaks
    drafting, it just means "no style learned yet")."""
    p = Path(path) if path is not None else default_style_path()
    if not p.exists():
        return StyleProfile()
    try:
        return StyleProfile.from_dict(
            json.loads(p.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, OSError, ValueError, AttributeError):
        return StyleProfile()


def save_style(profile: StyleProfile, path: str | Path | None = None) -> Path:
    """Save the profile locally. Never sent anywhere."""
    p = Path(path) if path is not None else default_style_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(profile.to_dict(), indent=2),
                 encoding="utf-8")
    return p


def learn_from_texts(texts: list[str],
                     path: str | Path | None = None) -> StyleProfile:
    """Learn from new sent-mail texts, merge with what is already
    stored, and save. Returns the merged profile."""
    merged = merge_styles(load_style(path), learn_style(texts))
    save_style(merged, path)
    return merged


# ------------------------------------------------------------------ applying
def style_hint(style: StyleProfile | None) -> str:
    """One sentence describing the style, for a model prompt. Empty
    when nothing has been learned — the model then drafts plainly."""
    if style is None or style.samples == 0:
        return ""
    bits = [f"the user writes in a {style.formality} tone"]
    if style.top_greeting:
        bits.append(f"usually opens with '{style.top_greeting}'")
    if style.top_closing:
        bits.append(f"usually signs off with '{style.top_closing}'")
    if style.avg_sentence_words:
        bits.append(
            f"average sentence is about "
            f"{round(style.avg_sentence_words)} words")
    if style.top_phrases:
        bits.append(
            "often uses phrases like " +
            ", ".join(f"'{p}'" for p in style.top_phrases[:3]))
    return "Match this style: " + "; ".join(bits) + "."


def apply_style(body: str, style: StyleProfile | None) -> str:
    """Adjust a draft to the learned style: swap in the user's usual
    greeting and sign-off. Nothing else is changed — no words are
    invented, and a draft with no learned style comes back untouched."""
    if style is None or style.samples == 0 or not body:
        return body
    out = body
    if style.top_greeting:
        # Replace a leading greeting word ("Hi"/"Hey"/"Hello"/"Dear")
        # with the one the user actually uses, keeping the rest.
        out = _GREETING_RE.sub(style.top_greeting.capitalize(), out, count=1)
    if style.top_closing:
        # Replace a trailing sign-off ("Thanks!"/"Cheers"/...) with the
        # user's usual one, keeping the punctuation the draft had.
        m = _CLOSING_RE.search(out.rstrip())
        if m:
            punct = "!" if m.group(0).rstrip().endswith("!") else ""
            closing = style.top_closing
            replacement = closing.capitalize() + punct
            out = out[:m.start()] + replacement + out[m.end():]
    return out


def describe(style: StyleProfile) -> str:
    """One-line human summary of what has been learned."""
    if style.samples == 0:
        return "No style learned yet — send some mail first, or keep the plain template."
    parts = [f"learned from {style.samples} message(s)",
             f"tone: {style.formality}"]
    if style.top_greeting:
        parts.append(f"opens with '{style.top_greeting}'")
    if style.top_closing:
        parts.append(f"signs off with '{style.top_closing}'")
    if style.avg_sentence_words:
        parts.append(
            f"~{round(style.avg_sentence_words)} words per sentence")
    return "Style: " + ", ".join(parts) + "."
