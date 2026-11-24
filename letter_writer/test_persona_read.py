"""Persona read (SSR): the rating math and the record, with a fake reader and fake embeddings."""
import pytest

from letter_writer.persona_read import ANCHOR_SETS, letters_of, persona_read, ssr_pmf


def test_ssr_pmf_weighs_similarity_above_the_least_similar_anchor():
    assert ssr_pmf([0.1, 0.2, 0.3, 0.4, 0.5]) == pytest.approx([0.0, 0.1, 0.2, 0.3, 0.4])
    assert ssr_pmf([0.7] * 5) == pytest.approx([0.2] * 5)


class FakeReader:
    """Replies by persona: the screener loves the letter, the others reject it."""

    def __init__(self):
        self.prompts = []

    def call(self, role, system, user_messages, **_):
        self.prompts.append((system, user_messages[0]))
        return " LOVE IT " if "screening applications" in system else "nope"

    def get_model_for_role(self, role):
        return "fake-reader"


def fake_embed(texts):
    """Anchor r of every set -> unit vector e_r; "LOVE IT" -> e_5, anything else -> e_1."""
    anchors = [a for s in ANCHOR_SETS for a in s]
    out = []
    for t in texts:
        r = anchors.index(t) % 5 if t in anchors else (4 if t == "LOVE IT" else 0)
        out.append([1.0 if i == r else 0.0 for i in range(5)])
    return out


def test_record_keeps_each_reply_with_its_persona_and_inputs():
    reader = FakeReader()
    meta = {"job_title": "Data Engineer", "company_name": "Acme", "hire_problem": "pipelines keep breaking"}
    rec = persona_read("Dear Acme, ...", job_text="We need a data engineer.", meta=meta, client=reader, embed=fake_embed, samples=2)

    assert len(reader.prompts) == 6
    by_key = {r["key"]: r for r in rec["readers"]}
    assert [len(r["replies"]) for r in rec["readers"]] == [2, 2, 2]
    assert by_key["screener"]["replies"][0]["text"] == "LOVE IT"
    assert by_key["screener"]["pmf"] == pytest.approx([0, 0, 0, 0, 1])
    assert by_key["manager"]["mean"] == pytest.approx(1.0)
    assert rec["mean"] == pytest.approx((5 + 1 + 1) / 3)
    assert "pipelines keep breaking" in by_key["manager"]["system"]
    assert "Dear Acme" in rec["user_prompt"] and "We need a data engineer." in rec["user_prompt"]
    assert rec["reader_model"] == "fake-reader"


def test_letters_of_lists_each_stored_version():
    state = {"vendors": {"openai": {"draft_letter": "a", "final_letter": "b"}, "gemini": {"draft_letter": "c", "final_letter": ""}}}
    assert letters_of(state) == [("openai draft", "a"), ("openai final", "b"), ("gemini draft", "c")]
