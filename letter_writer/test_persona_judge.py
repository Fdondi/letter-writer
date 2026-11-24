"""Persona judge: strictness ladder, blind swaps, side-by-side mapping, and the Jev client (no live APIs)."""
import json

import httpx
import pytest

from letter_writer import decision_model
from letter_writer.persona_judge import STRICTNESS, apply_swaps, side_by_side, single_reads, strict, strip_preamble
from letter_writer.persona_read import reader_personas

META = {"job_title": "Data Engineer", "company_name": "Acme"}
LETTERS = {"openai": ("final", "Dear Acme, I am Francesco, ex-Google."), "grok": ("final", "Hi Acme, Francesco here, Google's finest.")}


def flat_embed(texts):
    return [[1.0, 0.0] for _ in texts]


class FakeReader:
    """Says yes unless told it has very high standards; side by side it always prefers candidate A."""

    def __init__(self):
        self.calls = []

    def call(self, role, system, user_messages, **_):
        self.calls.append((role.value, system, user_messages[0]))
        if role.value == "extraction":
            return json.dumps({"swaps": [
                {"original": "Francesco", "kind": "first name", "replacements": ["Marco", "Luca"]},
                {"original": "Google", "kind": "employer", "replacements": ["Microsoft", "Amazon"]},
                {"original": "Acme", "kind": "employer", "replacements": ["X", "Y"]},
            ]})
        if "Candidate A" in user_messages[0]:
            return "A is clearly the best; B is fine."
        return "No." if "very high standards" in system else "Yes, invite."

    def get_model_for_role(self, role):
        return "fake-reader"


def fake_decide(state, questions):
    answers = {}
    for qid, q in questions.items():
        if q["type"] == "noul":
            answers[qid] = {"noul": 0.9 if ("Yes" in state or qid.endswith("_A")) else 0.1}
        else:
            answers[qid] = {"score": 4 if ("Yes" in state or qid.endswith("_A")) else 1, "confidence": 0.8}
    return {"model": "fake-jev", "answers": answers, "usage": {"input_tokens": 7}}


def test_strict_appends_the_level_to_the_instructions():
    base = reader_personas(META, ("addressee",))[0]
    assert strict(base, 0) is base
    assert strict(base, 2)["system"] == base["system"] + STRICTNESS[2]


def test_single_reads_get_stricter_until_some_reply_would_not_invite():
    levels = single_reads(LETTERS, job_text="Posting", meta=META, client=FakeReader(), decide=fake_decide, samples=2, embed=flat_embed)
    assert [lv["level"] for lv in levels] == [0, 1]
    assert levels[0]["all_invite"] and not levels[1]["all_invite"]
    assert levels[0]["summary"]["openai"]["convinced"] == 5.0 and levels[1]["summary"]["grok"]["invite"] == pytest.approx(0.1)
    reply = levels[0]["letters"]["openai"]["readers"][0]["replies"][0]
    assert reply["decision"]["model"] == "fake-jev" and "Yes, invite." in reply["decision"]["state"]


def test_swaps_are_whole_word_and_single_pass():
    swaps = [{"original": "Google", "replacements": ["Microsoft"]}, {"original": "Microsoft", "replacements": ["Apple"]}]
    assert apply_swaps("Google's team, not Googlers, then Microsoft", swaps, 0) == "Microsoft's team, not Googlers, then Apple"


def test_strip_preamble_only_cuts_a_wrapped_rewrite():
    wrapped = "Here’s the revised cover letter, addressing all feedback:\n\n---\n\nDear Fuse,\nI build.\n\n---\n"
    assert strip_preamble(wrapped) == ("Dear Fuse,\nI build.", "Here’s the revised cover letter, addressing all feedback:")
    plain = "Dear Fuse,\n\nOne line.\n---\nP.S. a note:"
    assert strip_preamble(plain) == (plain, "")


def test_side_by_side_is_blind_rotated_and_mapped_back():
    reader = FakeReader()
    side = side_by_side(LETTERS, job_text="Posting for Acme", meta=META, client=reader, decide=fake_decide, samples=2)
    blind = {x["vendor"]: x["blind_text"] for x in side["letters"]}
    assert blind == {"openai": "Dear Acme, I am Marco, ex-Microsoft.", "grok": "Hi Acme, Luca here, Amazon's finest."}
    assert [s["original"] for s in side["kept_names"]] == ["Acme"]  # in the posting
    assert [r["order"] for r in side["runs"]] == [["openai", "grok"], ["grok", "openai"]]
    prompt = next(u for role, _, u in reader.calls if role == "feedback")
    assert "you got two candidates who seem to have had an extremely similar career" in prompt
    assert side["question"] in prompt
    # The reader always prefers candidate A, so each vendor is first choice in the run that shows it first.
    assert side["summary"]["openai"]["first_choices"] == 1 and side["summary"]["grok"]["first_choices"] == 1
    assert side["runs"][1]["by_vendor"]["grok"]["convinced"] == 5.0


def test_decide_sends_the_phone_wire_format(monkeypatch):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"model": "jev-1.13.0", "answers": {"invite": {"noul": 0.7}}, "usage": {"input_tokens": 5}})

    monkeypatch.setenv("TYPESAFE_KEY", "k")
    monkeypatch.delenv("DECISION_MODEL_BASE_URL", raising=False)
    monkeypatch.delenv("DECISION_MODEL", raising=False)
    out = decision_model.decide("state", {"invite": {"type": "noul"}}, http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert out["answers"]["invite"]["noul"] == 0.7
    assert seen == {"url": "https://api.typesafe.ai/v1/systemone", "auth": "Bearer k", "body": {"model": "jev-1.13.0", "state": "state", "questions": {"invite": {"type": "noul"}}}}


def test_decide_without_a_key_fails_before_calling(monkeypatch):
    monkeypatch.setenv("TYPESAFE_KEY", "")
    with pytest.raises(decision_model.DecisionModelUnavailable):
        decision_model.decide("s", {})
