"""Persona compare: job specs, which letter per vendor, and the ranking's noise call (no API calls)."""
import pytest

from letter_writer.persona_compare import MIN_REPLY_SD, final_letters, parse_spec, ranking


def test_parse_spec():
    assert parse_spec("abc:openai, grok") == ("abc", ["openai", "grok"])
    assert parse_spec("abc") == ("abc", [])


def test_final_letter_else_draft_in_the_given_order():
    stored = [("openai draft", "o1"), ("openai final", "o2"), ("grok draft", "g1"), ("claude_code final", "c2")]
    assert final_letters(stored, ["grok", "openai"]) == {"grok": ("draft", "g1"), "openai": ("final", "o2")}
    assert list(final_letters(stored, [])) == ["openai", "grok", "claude_code"]


def test_ranking_calls_gaps_clear_only_beyond_twice_the_noise():
    rk = ranking({"a": [4.0, 4.0], "b": [3.95, 3.95], "c": [2.0, 2.0]})
    # identical pairs would give zero spread; the floor keeps a 0.05 gap within noise
    assert rk["reply_sd_used"] == MIN_REPLY_SD and rk["gap_se"] == pytest.approx(MIN_REPLY_SD)
    assert [r["letter"] for r in rk["order"]] == ["a", "b", "c"]
    assert [r["clear"] for r in rk["order"]] == [False, True, False]
    assert rk["order"][-1]["gap_to_next"] is None
