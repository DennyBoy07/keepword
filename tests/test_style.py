"""Tests for style learning (keepword/style.py) and styled drafts.

Offline, no network, no live accounts. Fixture texts stand in for the
user's own sent mail.
"""
from __future__ import annotations

from keepword.approval import draft_follow_up
from keepword.models import Todo
from keepword.providers import MockProvider
from keepword.style import (
    StyleProfile,
    apply_style,
    describe,
    learn_from_texts,
    learn_style,
    load_style,
    merge_styles,
    save_style,
    style_hint,
)

# Fixture sent mail: casual voice — "Hey", "Cheers", contractions.
CASUAL_MAIL = [
    "Hey Ana — just checking in on the Q4 numbers. Could you send them over when you've got a sec? Cheers!",
    "Hey team, quick update: we've shipped the new dashboard and it's looking great. Let me know what you think. Cheers!",
    "Hey Priya — thanks for the intro, really appreciate it. I'll follow up with them tomorrow. Cheers!",
]

FORMAL_MAIL = [
    "Dear Mr. Sharma, I am writing to confirm the meeting on Friday. Please let me know if the time is convenient. Best regards, Denny",
    "Dear Ms. Patel, Thank you for your email. I will review the proposal and respond by Monday. Kind regards, Denny",
]


def _todo():
    return Todo(id="td_1", title="Send the Q4 report", owed_by="Ana",
                due="2026-12-18")


# ------------------------------------------------------------------ learning
def test_learn_style_counts_greetings_and_closings():
    profile = learn_style(CASUAL_MAIL)
    assert profile.samples == 3
    assert profile.top_greeting == "hey"
    assert profile.top_closing == "cheers"
    assert profile.greetings["hey"] == 3
    assert profile.closings["cheers"] == 3


def test_learn_style_empty_input_is_empty_profile():
    profile = learn_style([])
    assert profile.samples == 0
    assert profile.top_greeting == ""
    assert profile.top_closing == ""
    assert profile.formality == "neutral"


def test_learn_style_sentence_stats_and_rates():
    profile = learn_style(CASUAL_MAIL)
    assert profile.avg_sentence_words > 3
    assert profile.avg_words_per_message > 10
    assert profile.contraction_rate > 0  # "you've", "it's"
    assert profile.exclamation_rate > 0  # "Cheers!" sentences
    assert profile.thanks_rate > 0  # one mail says "thanks"


def test_learn_style_formality_casual_vs_formal():
    assert learn_style(CASUAL_MAIL).formality == "casual"
    assert learn_style(FORMAL_MAIL).formality == "formal"


def test_learn_style_common_phrases():
    profile = learn_style(CASUAL_MAIL)
    assert profile.common_phrases
    assert any("hey" in p or "cheers" in p or "let me know" in p
               for p in profile.common_phrases)


def test_merge_styles_weights_by_samples():
    a = learn_style(CASUAL_MAIL)
    b = learn_style(FORMAL_MAIL)
    merged = merge_styles(a, b)
    assert merged.samples == 5
    assert merged.greetings["hey"] == 3
    assert merged.greetings["dear"] == 2
    assert merged.top_greeting == "hey"
    assert merged.top_closing in ("cheers", "best regards", "kind regards")


def test_merge_with_empty_profile_is_identity():
    profile = learn_style(CASUAL_MAIL)
    assert merge_styles(profile, StyleProfile()) == profile
    assert merge_styles(StyleProfile(), profile) == profile


# ---------------------------------------------------------------------- I/O
def test_save_and_load_style_round_trip(tmp_path):
    path = tmp_path / "style.json"
    profile = learn_style(CASUAL_MAIL)
    save_style(profile, path)
    loaded = load_style(path)
    assert loaded.samples == 3
    assert loaded.top_greeting == "hey"
    assert loaded.top_closing == "cheers"
    assert loaded.formality == "casual"


def test_load_style_missing_file_is_empty(tmp_path):
    assert load_style(tmp_path / "nope.json").samples == 0


def test_load_style_corrupt_file_is_empty_not_a_crash(tmp_path):
    path = tmp_path / "style.json"
    path.write_text("{not json", encoding="utf-8")
    assert load_style(path).samples == 0


def test_learn_from_texts_merges_and_saves(tmp_path):
    path = tmp_path / "style.json"
    first = learn_from_texts(CASUAL_MAIL[:2], path)
    assert first.samples == 2
    merged = learn_from_texts(CASUAL_MAIL[2:], path)
    assert merged.samples == 3
    assert load_style(path).samples == 3


# ------------------------------------------------------------------ applying
def test_apply_style_swaps_greeting_and_closing():
    profile = learn_style(CASUAL_MAIL)
    body = ("Hi Ana — just following up on this: Send the Q4 report. "
            "It's due 2026-12-18 on my list. Could you share a quick "
            "update when you get a moment? Thanks!")
    styled = apply_style(body, profile)
    assert styled.startswith("Hey Ana —")
    assert styled.rstrip().endswith("Cheers!")
    assert "Send the Q4 report" in styled  # the content is untouched


def test_apply_style_no_style_leaves_draft_untouched():
    body = "Hi Ana — just following up. Thanks!"
    assert apply_style(body, None) == body
    assert apply_style(body, StyleProfile()) == body


def test_style_hint_describes_learned_style():
    profile = learn_style(CASUAL_MAIL)
    hint = style_hint(profile)
    assert "casual" in hint
    assert "'hey'" in hint
    assert "'cheers'" in hint
    assert style_hint(None) == ""
    assert style_hint(StyleProfile()) == ""


def test_describe_summarises_profile():
    assert "No style learned yet" in describe(StyleProfile())
    text = describe(learn_style(CASUAL_MAIL))
    assert "3 message" in text
    assert "casual" in text


# ------------------------------------------------------- drafts in your voice
def test_draft_follow_up_template_uses_learned_style():
    profile = learn_style(CASUAL_MAIL)
    _, body = draft_follow_up(_todo(), style=profile)
    assert body.startswith("Hey Ana —")
    assert body.rstrip().endswith("Cheers!")
    assert "Send the Q4 report" in body


def test_draft_follow_up_without_style_is_unchanged():
    _, body = draft_follow_up(_todo())
    assert body.startswith("Hi Ana —")
    assert body.rstrip().endswith("Thanks!")


def test_draft_follow_up_provider_plus_style():
    profile = learn_style(CASUAL_MAIL)
    _, body = draft_follow_up(_todo(), provider=MockProvider(),
                              style=profile)
    # Mock provider drafts "Hi — just following up ... Thanks!";
    # the learned style swaps the greeting and the sign-off.
    assert body.startswith("Hey —")
    assert body.rstrip().endswith("Cheers!")
