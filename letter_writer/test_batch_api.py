"""Letters through the vendors' batch APIs, replayed across wakes: real clients, fake SDK objects."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from google.genai import types

from letter_writer.clients import batch_api
from letter_writer.clients.base import BaseClient, ModelRole
from letter_writer.clients.gemini import GeminiClient
from letter_writer.clients.openai import OpenAIClient


@pytest.fixture(autouse=True)
def log_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(batch_api, "LOG_DIR", tmp_path)


def _completion(text):
    return {
        "id": "c1", "object": "chat.completion", "created": 1, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
    }


class FakeOpenAI:
    """The parts of the OpenAI SDK the client and the Batch API path use."""

    def __init__(self):
        from openai.types.chat import ChatCompletion

        self.realtime, self.submitted, self.answer = 0, [], None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.files = SimpleNamespace(create=self._upload, content=self._content)
        self.batches = SimpleNamespace(create=self._batch, retrieve=self._retrieve)
        self._completion = ChatCompletion

    def _create(self, **request):
        self.realtime += 1
        return self._completion.model_validate(_completion("the plan"))

    def _upload(self, file, purpose):
        assert purpose == "batch"
        self.submitted.append(json.loads(file[1].decode("utf-8")))
        return SimpleNamespace(id=f"file-{len(self.submitted)}")

    def _batch(self, input_file_id, endpoint, completion_window):
        assert endpoint == "/v1/chat/completions" and completion_window == "24h"
        return SimpleNamespace(id=f"batch-{len(self.submitted)}")

    def _retrieve(self, batch_id):
        done = self.answer is not None
        return SimpleNamespace(
            status="completed" if done else "in_progress", in_progress_at=1_800_000_000,
            completed_at=1_800_003_600 if done else None, failed_at=None, expired_at=None, cancelled_at=None,
            output_file_id="out-1" if done else None, error_file_id=None, errors=None,
        )

    def _content(self, file_id):
        row = {"custom_id": "letter", "response": {"status_code": 200, "body": _completion(self.answer)}}
        return SimpleNamespace(text=json.dumps(row) + "\n")


def _openai(api):
    client = OpenAIClient.__new__(OpenAIClient)  # no API key needed: the SDK object is a fake
    BaseClient.__init__(client)
    client.client = api
    client._vendor_key, client._role_overrides = "openai", {}
    return client


def _wake(api, job="job-1"):
    """One daemon wake of the vendor's run: a plan, then the draft (a letter call)."""
    with batch_api.replaying(job, "openai"):
        client = batch_api.wrap(_openai(api), "openai")
        plan = client.call(ModelRole.LETTER_PLAN, "system", ["plan it"])
        with batch_api.letter_call():
            letter = client.call(ModelRole.LETTER_DRAFT, "system", [f"write it from {plan}"])
        return letter


def test_the_letter_goes_by_batch_and_the_run_replays_until_it_answers():
    api = FakeOpenAI()
    with pytest.raises(batch_api.BatchPending):
        _wake(api)
    assert api.realtime == 1 and len(api.submitted) == 1
    assert api.submitted[0]["body"]["messages"][-1]["content"] == "write it from the plan"

    with pytest.raises(batch_api.BatchPending):
        _wake(api)  # the plan comes from the log; the batch is polled, not sent again
    assert api.realtime == 1 and len(api.submitted) == 1

    api.answer = "Dear FAKE team"
    assert _wake(api) == "Dear FAKE team"
    assert api.realtime == 1 and len(api.submitted) == 1

    log = batch_api.CallLog("job-1", "openai")
    [b] = log.batches()
    assert b["vendor"] == "openai" and b["role"] == "letter_draft" and b["batch_id"] == "batch-1"
    assert b["submitted_at"] and b["started_at"].startswith("2027-01-15") and b["completed_at"] > b["started_at"]

    # Batch calls cost half the realtime price; the whole run's cost is in the log.
    full = _openai(api)
    model = full.get_model_for_role(ModelRole.LETTER_DRAFT)
    full.track_cost(model, 1000, 500)
    plan_cost = next(e["cost"] for e in log.entries.values() if "batches" not in e)
    assert log.total_cost() == pytest.approx(plan_cost + full.total_cost / 2)
    assert _wake(api) == "Dear FAKE team", "a finished run replays entirely from the log"


def test_identical_calls_in_one_run_get_their_own_answers():
    log = batch_api.CallLog("job-2", "openai")
    first, second = log.key(["draft", "same prompt"]), log.key(["draft", "same prompt"])
    assert first != second and first.split("#")[0] == second.split("#")[0]
    assert batch_api.CallLog("job-2", "openai").key(["draft", "same prompt"]) == first, "a new run counts again"


def test_laya_verdicts_are_saved_once_and_reused_on_every_wake():
    def comments():  # a replayed comment call parses to the same text with new ids each run
        return {"accuracy": [{"id": str(object()), "type": "PLEASE_FIX", "observation": "Wrong year"}], "human": []}

    runs = []

    def laya_up(feedback, letter):
        runs.append("up")
        feedback["accuracy"][0].update(laya_verdict="invalid", laya_probability=0.1)

    def laya_down(feedback, letter):
        runs.append("down")
        feedback["accuracy"][0]["laya_verdict"] = "unscored"

    with batch_api.replaying("job-6", "openai"):
        first = comments()
        batch_api.replay_annotations(first, "the draft", laya_up)
    with batch_api.replaying("job-6", "openai"):  # next wake, Ollaya is down
        again = comments()
        batch_api.replay_annotations(again, "the draft", laya_down)
    assert runs == ["up"]
    assert again["accuracy"][0]["laya_verdict"] == "invalid" and again["accuracy"][0]["laya_probability"] == 0.1
    assert again["accuracy"][0]["id"] != first["accuracy"][0]["id"]

    # Outside batch mode Laya runs every time, as before.
    batch_api.replay_annotations(comments(), "the draft", laya_down)
    assert runs == ["up", "down"]


def test_wrap_only_applies_to_the_replayed_vendor():
    plain = object()
    assert batch_api.wrap(plain, "openai") is plain
    with batch_api.replaying("job-3", "gemini"):
        assert batch_api.wrap(plain, "openai") is plain
        assert isinstance(batch_api.wrap(plain, "gemini"), batch_api.ReplayClient)


class FakeGenai:
    def __init__(self):
        self.created, self.cancelled, self.done = [], [], False
        self.batches = SimpleNamespace(create=self._create, get=self._get, cancel=lambda name: self.cancelled.append(name))
        self.models = SimpleNamespace(generate_content=lambda **kw: pytest.fail("the letter must go by batch"))

    def _create(self, model, src):
        assert isinstance(src[0], types.InlinedRequest) and src[0].config.system_instruction == "system"
        self.created.append(model)
        return SimpleNamespace(name=f"batches/{len(self.created)}")

    def _get(self, name):
        response = types.GenerateContentResponse(
            candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text="Liebes FAKE Team")]))],
            usage_metadata=types.GenerateContentResponseUsageMetadata(prompt_token_count=100, candidates_token_count=50),
        )
        state = types.JobState.JOB_STATE_SUCCEEDED if self.done else types.JobState.JOB_STATE_RUNNING
        return types.BatchJob(
            name=name, state=state, start_time=datetime(2026, 11, 27, 8, tzinfo=timezone.utc),
            end_time=datetime(2026, 11, 27, 9, tzinfo=timezone.utc) if self.done else None,
            dest=types.BatchJobDestination(inlined_responses=[types.InlinedResponse(response=response)]) if self.done else None,
        )


def _gemini_letter(api):
    client = GeminiClient.__new__(GeminiClient)
    BaseClient.__init__(client)
    client.client = api
    client._vendor_key, client._role_overrides = "gemini", {}
    with batch_api.replaying("job-4", "gemini"):
        wrapped = batch_api.wrap(client, "gemini")
        with batch_api.letter_call():
            return wrapped.call(ModelRole.LETTER_REFINE, "system", ["rewrite it"])


def test_gemini_letter_by_batch_and_the_24_hour_deadline():
    api = FakeGenai()
    with pytest.raises(batch_api.BatchPending):
        _gemini_letter(api)
    api.done = True
    assert _gemini_letter(api) == "Liebes FAKE Team"
    assert batch_api.CallLog("job-4", "gemini").batches()[0]["completed_at"].startswith("2026-11-27T09")

    # A batch older than the deadline is cancelled and the letter fails (no new batch, no retry).
    api.done = False
    log = batch_api.CallLog("job-5", "gemini")
    with pytest.raises(batch_api.BatchPending):
        with batch_api.replaying("job-5", "gemini"):
            client = GeminiClient.__new__(GeminiClient)
            BaseClient.__init__(client)
            client.client, client._vendor_key, client._role_overrides = api, "gemini", {}
            with batch_api.letter_call():
                batch_api.wrap(client, "gemini").call(ModelRole.LETTER_DRAFT, "system", ["late"])
    log = batch_api.CallLog("job-5", "gemini")
    [(key, entry)] = log.entries.items()
    entry["batches"][0]["submitted_at"] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    log.put(key, batches=entry["batches"])
    with pytest.raises(batch_api.BatchFailed, match="within 24 hours"):
        with batch_api.replaying("job-5", "gemini"):
            with batch_api.letter_call():
                batch_api.wrap(client, "gemini").call(ModelRole.LETTER_DRAFT, "system", ["late"])
    assert api.cancelled == ["batches/2"] and len(api.created) == 2
    assert batch_api.CallLog("job-5", "gemini").batches()[0]["status"] == "timeout"
