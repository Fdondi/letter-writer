"""Persona feedback: every reaction to one letter reaches the prompt, items come back anchored (no live APIs)."""
import json

from letter_writer.persona_feedback import letter_feedback, reactions


def _level(strictness, replies):
    return {"strictness": strictness, "letters": {
        "openai": {"readers": [{"replies": [{"text": t} for t in replies]}]},
        "grok": {"readers": [{"replies": [{"text": "Grok reply."}]}]},
    }}


JOB = {
    "job_text": "Posting for Acme.",
    "letters": [{"vendor": "openai", "text": "Dear Acme,\nI cut runtime from days to hours.\nFrancesco"}, {"vendor": "grok", "text": "Hi"}],
    "single": [_level("", ["Invite; strong numbers."]), _level(" You have very high standards.", ["Pass; too generic."])],
    "side": {
        "labels": ["A", "B"],
        "letters": [{"vendor": "openai"}, {"vendor": "grok"}],
        "swaps": [{"original": "Francesco", "replacements": ["Marco", "Luca"]}],
        "runs": [{"order": ["grok", "openai"], "discussion": "B lists numbers but no story."}],
    },
}


class FakeWriter:
    def __init__(self):
        self.prompts = []

    def call(self, role, system, user_messages, **_):
        self.prompts.append((role.value, system, user_messages[0]))
        return json.dumps({"items": [
            {"observation": "2 of 3 reads: generic opening.", "type": "PLEASE_FIX", "quote": "Dear Acme,"},
            {"observation": "2 of 3 reads: concrete runtime numbers.", "type": "ALREADY_GOOD", "quote": "days to hours"},
        ]})


def test_reactions_cover_every_read_with_label_and_swaps():
    text, n = reactions(JOB, "openai")
    assert n == 3
    assert "Read 1 (alone):\nInvite; strong numbers." in text
    assert "Read 2 (alone, reader told: You have very high standards.):" in text
    assert "this letter is Candidate B, names changed: Francesco shown as Marco" in text
    assert "Grok reply." not in text


def test_letter_feedback_returns_pipeline_items_anchored_to_the_letter():
    writer = FakeWriter()
    fb = letter_feedback(JOB, "openai", JOB["letters"][0]["text"], writer)
    role, system, prompt = writer.prompts[0]
    assert role == "feedback" and "the overlap between the applicants itself" in system
    assert "========== Cover Letter to Check:\nDear Acme," in prompt and "Reader reactions (3 reads)" in prompt
    assert fb["reads"] == 3
    assert [(it["type"], it["matched_text"]) for it in fb["items"]] == [("PLEASE_FIX", "Dear Acme,"), ("ALREADY_GOOD", "days to hours")]
