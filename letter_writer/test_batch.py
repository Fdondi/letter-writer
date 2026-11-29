"""The opportunity batch end to end: Firestore emulator, fixture LLM clients, no real services."""
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from letter_writer import batch
from letter_writer import client as client_module
from letter_writer import firestore_store
from letter_writer import opportunity_store as ops
from letter_writer.clients import batch_api
from letter_writer.tests.fake_llm import FakeClient, fake_get_client_factory, patch_everywhere

USER = "100200300400500600700"
ALERTS = Path(__file__).parent / "tests" / "fixtures" / "alerts"
JOB_URL = "https://www.jobs.ch/de/stellenangebote/detail/11111111-2222-4333-8444-555555555555/"
JOB_TEXT = "FAKE Fixture Engineer at FAKE Fixture Works in FAKE City. You know FixtureStack and FixtureLang."
PROFILE = {
    "cv_revisions": [{"content": "CV: FixtureStack professional, some FixtureLang.", "created_at": "2026-05-01T00:00:00"}],
}


@pytest.fixture(autouse=True)
def no_cursor_cli(monkeypatch):
    """Vendor lists must not depend on whether this machine has the Cursor CLI."""
    monkeypatch.setattr("letter_writer.clients.cursor.cursor_binary", lambda: None)


@pytest.fixture
def fakes(monkeypatch):
    """Fixture clients for every vendor; no RAG, no company research cache, no profile reads."""
    import letter_writer.research as research
    import letter_writer_server.api.extract_pipeline as extract_pipeline

    def install(fail=None, profile=PROFILE):
        patch_everywhere(monkeypatch, client_module.get_client, fake_get_client_factory(fail))
        patch_everywhere(monkeypatch, firestore_store.get_user_data, lambda user_id, use_cache=True: profile)

    install()
    monkeypatch.setattr(extract_pipeline, "get_collection", lambda: None)
    monkeypatch.setattr(extract_pipeline, "OpenAI", lambda *a, **k: object())
    monkeypatch.setattr(extract_pipeline, "retrieve_similar_job_offers", lambda *a, **k: [])
    research_calls = []

    def fake_research(**kwargs):
        research_calls.append(kwargs)
        return {"results": {"openai": {"report": "FAKE research report on FAKE Fixture Works."}}, "source": "new"}

    monkeypatch.setattr(research, "perform_company_research", fake_research)
    monkeypatch.setenv("LW_USER_ID", USER)
    FakeClient.calls.clear()
    install.research_calls = research_calls
    return install


def _seed(store, url=JOB_URL, text=JOB_TEXT, vendors=None):
    opp_id, status, _ = store.capture(USER, url=url, text=text, via="extension", vendors_requested=vendors)
    assert status == ops.CAPTURED
    return opp_id


def _mail_file(tmp_path, names):
    path = tmp_path / "mail.jsonl"
    path.write_text("\n".join(json.dumps(json.loads((ALERTS / n).read_text(encoding="utf-8"))) for n in names) + "\nnot json\n", encoding="utf-8")
    return path


# --- propose ---------------------------------------------------------------------------------


# --- run-captured ----------------------------------------------------------------------------


def test_run_captured_drafts_with_every_vendor_and_saves_the_session(opportunity_store, fakes, monkeypatch):
    # A fixed CLI presence so the fallback order is deterministic: claude_code, then the API defaults.
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    store = opportunity_store
    opp_id = _seed(store)
    report = batch.run_captured(store, USER, cli_vendors=["openai", "mistral"], spending_check=None)
    # Two requested vendors are not enough for ready: a third letter comes from the fallback vendor.
    assert report == [{"id": opp_id, "status": ops.READY, "vendors_done": ["openai", "mistral", "claude_code"], "vendors_failed": {}}]

    opp = store.get(opp_id)
    assert opp["status"] == ops.READY and opp["lease"] is None
    assert opp["vendors_done"] == ["openai", "mistral", "claude_code"]
    assert opp["input_needed_count"] > 0
    # The questions themselves ride along on the job, so the web can list them without the state.
    assert len(opp["input_needed"]) == opp["input_needed_count"]
    assert all(q["vendor"] and q["category"] in ops.FEEDBACK_CATEGORIES and q["user_instructions"] for q in opp["input_needed"])
    assert opp["fit_summary"]["matched"] == ["FixtureStack"]
    assert opp["company"] == "" or opp["company"] == "FAKE Fixture Works"
    assert opp["cost_subscription_estimate_usd"] == 0

    state = store.load_state(opp_id, USER)
    assert "cv_text" not in state and "user" not in state
    assert state["job_text"]
    assert state["metadata"]["common"]["company_name"] == "FAKE Fixture Works"
    for vendor in ("openai", "mistral", "claude_code"):
        v = state["vendors"][vendor]
        assert v["letter_plan"].startswith(f"[{vendor}]")
        assert v["draft_letter"].startswith(f"[{vendor}]")
        assert v["final_letter"].startswith(f"[{vendor}]")
        assert v["company_report"] == "FAKE research report on FAKE Fixture Works."
    # Research ran once for all vendors.
    assert len(fakes.research_calls) == 1


def test_incipit_and_outline_given_at_approval_reach_the_prompts(opportunity_store, fakes):
    store = opportunity_store
    opp_id, _ = store.upsert_proposed(USER, url=JOB_URL, text=JOB_TEXT)
    store.approve(opp_id, user_id=USER, guidance=ops.guidance_fields(" Dear FAKE team, ", "1. FixtureStack\n2. Why FAKE City"))
    batch.run_captured(store, USER, cli_vendors=["openai"], spending_check=None)
    note = store.load_state(opp_id, USER)["metadata"]["common"]["additional_user_info"]
    assert note == batch.guidance_note(store.get(opp_id))
    assert "Dear FAKE team," in note and "2. Why FAKE City" in note
    assert batch.guidance_note({"incipit": "  "}) == ""


def _roles(vendor):
    return [c["role"] for c in FakeClient.calls if c["vendor"] == vendor]


def test_zero_rounds_with_comments_is_the_draft_commented(opportunity_store, fakes):
    store = opportunity_store
    opp_id = _seed(store)
    batch.run_captured(store, USER, cli_vendors=["openai"], settings=batch.DraftSettings(rewrite_rounds=0, final_feedback=True), spending_check=None)
    v = store.load_state(opp_id, USER)["vendors"]["openai"]
    assert v["draft_letter"] and not v.get("final_letter")
    assert v["feedback"] and v["comments_on"] == "draft_letter"
    assert "letter_refine" not in _roles("openai")
    opp = store.get(opp_id)
    assert opp["rewrite_rounds"] == 0 and opp["final_feedback"] is True


def test_zero_rounds_without_comments_is_the_bare_draft(opportunity_store, fakes):
    store = opportunity_store
    opp_id = _seed(store)
    batch.run_captured(store, USER, cli_vendors=["openai"], settings=batch.DraftSettings(rewrite_rounds=0, final_feedback=False), spending_check=None)
    v = store.load_state(opp_id, USER)["vendors"]["openai"]
    assert v["draft_letter"] and not v.get("feedback") and v["comments_on"] is None
    assert not {"feedback", "feedback_review", "letter_refine"} & set(_roles("openai")), "no checks nobody reads"


def test_two_rounds_rewrite_twice_and_comment_the_last_version(opportunity_store, fakes, monkeypatch):
    import letter_writer.phased_service as phased

    store = opportunity_store
    opp_id = _seed(store)
    store._ref(opp_id).update({"rewrite_rounds": 2, "final_feedback": True})
    rechecked = []
    real_check = phased.check_letter

    def spy(**kwargs):
        if getattr(kwargs.get("vendor"), "value", kwargs.get("vendor")) == "openai":
            rechecked.append(kwargs["letter"])
        return real_check(**kwargs)

    monkeypatch.setattr(phased, "check_letter", spy)
    batch.run_captured(store, USER, cli_vendors=["openai"], spending_check=None)  # the job's settings, not the CLI default
    assert _roles("openai").count("letter_refine") == 2
    v = store.load_state(opp_id, USER)["vendors"]["openai"]
    # The draft phase comments the draft; then the first rewrite and the last version are commented.
    assert len(rechecked) == 2 and rechecked[-1] == v["final_letter"]
    v = store.load_state(opp_id, USER)["vendors"]["openai"]
    assert v["comments_on"] == "final_letter" and v["batch_settings"] == {"rewrite_rounds": 2, "final_feedback": True}
    assert v["final_letter"].startswith("[openai]") and v["feedback"]


def test_one_round_without_final_comments_is_the_old_behaviour(opportunity_store, fakes):
    store = opportunity_store
    opp_id = _seed(store)
    batch.run_captured(store, USER, cli_vendors=["openai"], settings=batch.DraftSettings(rewrite_rounds=1, final_feedback=False), spending_check=None)
    v = store.load_state(opp_id, USER)["vendors"]["openai"]
    assert _roles("openai").count("letter_refine") == 1 and v["comments_on"] == "draft_letter"


def test_new_settings_redraft_but_keep_the_old_letter_if_that_fails(opportunity_store, fakes):
    store = opportunity_store
    opp_id = _seed(store)
    batch.run_captured(store, USER, cli_vendors=["openai"], spending_check=None)
    old = store.load_state(opp_id, USER)["vendors"]["openai"]
    store.set_status(opp_id, ops.CAPTURED, from_states=[ops.READY], user_id=USER, fields={"rewrite_rounds": 0})
    fakes({"openai": {"letter_draft"}})
    batch.run_captured(store, USER, cli_vendors=["openai"], spending_check=None)
    opp = store.get(opp_id)
    assert opp["status"] == ops.READY and "openai" in opp["vendors_failed"]
    assert store.load_state(opp_id, USER)["vendors"]["openai"] == old


def test_jobs_own_vendor_list_is_ignored_and_spending_limit_only_stops_api_vendors(opportunity_store, fakes):
    store = opportunity_store
    opp_id = _seed(store, vendors=["gemini"])  # the phone's choice: no longer used
    checked = []

    def over_limit(user_id):
        checked.append(user_id)
        return "Daily spending limit of $5.00 reached."

    report = batch.run_captured(store, USER, cli_vendors=["claude_code", "openai"], spending_check=over_limit)
    assert checked == [USER]
    # Only the subscription vendor can run under the limit, so the job cannot reach
    # MIN_READY_LETTERS letters and goes to failed (the error bucket), not ready.
    assert report[0]["status"] == ops.FAILED
    opp = store.get(opp_id)
    assert opp["vendors_done"] == ["claude_code"]
    assert opp["vendors_failed"] == {"openai": "Daily spending limit of $5.00 reached."}
    assert {c["vendor"] for c in FakeClient.calls} >= {"claude_code"}
    assert "gemini" not in {c["vendor"] for c in FakeClient.calls}


def test_a_failing_vendor_is_recorded_and_another_vendor_is_tried(opportunity_store, fakes, monkeypatch):
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    fakes({"mistral": {"letter_plan"}})
    store = opportunity_store
    opp_id = _seed(store)
    batch.run_captured(store, USER, cli_vendors=["openai", "mistral"], spending_check=None)
    opp = store.get(opp_id)
    assert opp["status"] == ops.READY
    # mistral errored, so the missing letters come from untried vendors (claude_code, gemini).
    assert set(opp["vendors_done"]) == {"openai", "claude_code", "gemini"}
    assert "fake mistral failure in letter_plan" in opp["vendors_failed"]["mistral"]
    assert {c["vendor"] for c in FakeClient.calls} >= {"claude_code", "gemini"}


def test_fewer_than_three_letters_is_not_ready(opportunity_store, fakes, monkeypatch):
    """Ready needs at least MIN_READY_LETTERS letters: when every other vendor errors too,
    the job goes to the failed bucket instead."""
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: None)
    all_but_two = {v.value: {"letter_plan"} for v in batch.ModelVendor if v.value not in ("openai", "gemini")}
    fakes(all_but_two)
    store = opportunity_store
    opp_id = _seed(store)
    report = batch.run_captured(store, USER, cli_vendors=["openai", "gemini"], spending_check=None)
    assert report[0]["status"] == ops.FAILED
    opp = store.get(opp_id)
    assert opp["status"] == ops.FAILED
    assert opp["vendors_done"] == ["openai", "gemini"]
    # Every untried vendor (no CLI here, anthropic runs as claude_code) was tried and errored.
    assert set(opp["vendors_failed"]) == {"mistral", "grok", "deepseek", "local"}


def test_all_vendors_failing_marks_failed_and_retry_requeues(opportunity_store, fakes, capsys):
    fakes({v.value: {"letter_draft"} for v in batch.ModelVendor})
    store = opportunity_store
    opp_id = _seed(store)
    report = batch.run_captured(store, USER, cli_vendors=["openai"], spending_check=None)
    assert report[0]["status"] == ops.FAILED
    assert store.get(opp_id)["status"] == ops.FAILED
    assert batch.main(["retry", opp_id], store=store) == 0
    opp = store.get(opp_id)
    assert opp["status"] == ops.CAPTURED and opp["vendors_failed"] == {}
    with pytest.raises(ops.TransitionError):
        batch.retry(store, USER, opp_id)


def test_retry_keeps_finished_vendors_and_drafts_only_the_rest(opportunity_store, fakes, monkeypatch):
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    # Only openai works on the first run: every fallback vendor errors too, so the job fails
    # with the single letter it has.
    fakes({v.value: {"letter_plan"} for v in batch.ModelVendor if v.value != "openai"})
    store = opportunity_store
    opp_id = _seed(store)
    batch.run_captured(store, USER, cli_vendors=["openai", "mistral"], spending_check=None)
    first = store.load_state(opp_id, USER)
    assert store.get(opp_id)["vendors_done"] == ["openai"]
    assert store.get(opp_id)["status"] == ops.FAILED

    fakes()  # every vendor works again
    FakeClient.calls.clear()
    batch.retry(store, USER, opp_id)
    report = batch.run_captured(store, USER, cli_vendors=["openai", "mistral"], spending_check=None)
    assert report[0]["vendors_done"] == ["openai", "mistral", "claude_code"] and report[0]["vendors_failed"] == {}
    openai_roles = {c["role"] for c in FakeClient.calls if c["vendor"] == "openai"}
    # Only the missing vendor drafts; openai just links the shared questions across both drafts.
    assert openai_roles == {"feedback_review"}, openai_roles
    assert {"letter_plan", "letter_draft", "letter_refine"} <= {c["role"] for c in FakeClient.calls if c["vendor"] == "mistral"}
    assert len(fakes.research_calls) == 1, "extraction and research are reused, not repeated"
    state = store.load_state(opp_id, USER)
    assert state["vendors"]["openai"] == first["vendors"]["openai"]
    assert state["vendors"]["mistral"]["final_letter"].startswith("[mistral]")
    assert state["vendors"]["mistral"]["company_report"] == first["vendors"]["openai"]["company_report"]


def test_a_vendor_failing_again_on_retry_keeps_the_ones_that_succeeded(opportunity_store, fakes, monkeypatch):
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    fakes({"mistral": {"letter_plan"}})
    store = opportunity_store
    opp_id = _seed(store)
    batch.run_captured(store, USER, cli_vendors=["openai", "mistral"], spending_check=None)
    kept = store.load_state(opp_id, USER)["vendors"]["openai"]
    batch.retry(store, USER, opp_id)
    batch.run_captured(store, USER, cli_vendors=["openai", "mistral"], spending_check=None)  # mistral still failing
    opp = store.get(opp_id)
    assert opp["status"] == ops.READY
    assert set(opp["vendors_done"]) == {"openai", "claude_code", "gemini"} and "mistral" in opp["vendors_failed"]
    assert store.load_state(opp_id, USER)["vendors"]["openai"] == kept


def test_a_finished_draft_survives_a_new_vendor_list(opportunity_store, fakes, monkeypatch):
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    store = opportunity_store
    opp_id = _seed(store)
    batch.run_captured(store, USER, cli_vendors=["openai"], spending_check=None)
    kept = store.load_state(opp_id, USER)["vendors"]["openai"]
    # The same posting drafted again with another vendor list.
    store.set_status(opp_id, ops.CAPTURED, from_states=[ops.READY], user_id=USER)
    FakeClient.calls.clear()
    # The first run's fallbacks were claude_code and mistral; gemini is new.
    batch.run_captured(store, USER, cli_vendors=["gemini"], spending_check=None)
    state = store.load_state(opp_id, USER)
    assert state["vendors"]["openai"] == kept
    assert state["vendors"]["gemini"]["final_letter"].startswith("[gemini]")
    assert set(store.get(opp_id)["vendors_done"]) == {"openai", "claude_code", "gemini", "mistral"}
    assert "letter_plan" not in {c["role"] for c in FakeClient.calls if c["vendor"] == "openai"}


def test_drafts_written_before_a_run_dies_are_kept(opportunity_store, fakes, monkeypatch):
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    store = opportunity_store
    opp_id = _seed(store)

    def crash(session, states):
        raise RuntimeError("the run died after drafting")

    monkeypatch.setattr(batch.headless, "merge_vendor_states", crash)
    batch.run_captured(store, USER, cli_vendors=["openai", "mistral"], spending_check=None)
    assert store.get(opp_id)["status"] == ops.FAILED
    saved = store.load_state(opp_id, USER)["vendors"]
    assert set(saved) == {"openai", "mistral", "claude_code"}, "each draft was stored as it finished"

    monkeypatch.undo()
    fakes()
    FakeClient.calls.clear()
    batch.retry(store, USER, opp_id)
    report = batch.run_captured(store, USER, cli_vendors=["openai", "mistral"], spending_check=None)
    assert report[0]["status"] == ops.READY and set(report[0]["vendors_done"]) == {"openai", "mistral", "claude_code"}
    assert not {"letter_plan", "letter_draft", "letter_refine"} & {c["role"] for c in FakeClient.calls}, "nothing drafted twice"
    assert store.load_state(opp_id, USER)["vendors"] == saved


def test_new_posting_text_drafts_every_vendor_again(opportunity_store, fakes):
    store = opportunity_store
    opp_id = _seed(store)
    batch.run_captured(store, USER, cli_vendors=["openai"], spending_check=None)
    store.set_status(opp_id, ops.CAPTURED, from_states=[ops.READY], user_id=USER, fields={"capture": {"text": JOB_TEXT + " Now also FixtureOps.", "via": "share_text"}})
    FakeClient.calls.clear()
    batch.run_captured(store, USER, cli_vendors=["openai"], spending_check=None)
    assert "openai" in {c["vendor"] for c in FakeClient.calls}
    assert len(fakes.research_calls) == 2


def test_progress_shows_each_step_and_finished_vendor_then_clears(opportunity_store, fakes, monkeypatch):
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    store = opportunity_store
    opp_id = _seed(store)
    seen = []
    real = store.report_progress

    def spy(job_id, owner, progress):
        written = real(job_id, owner, progress)
        seen.append({"step": progress["step"], "done": sorted(progress["vendors_done"]), "total": progress["vendors_total"], "written": written})
        return written

    monkeypatch.setattr(store, "report_progress", spy)
    batch.run_captured(store, USER, cli_vendors=["openai", "mistral"], spending_check=None)
    assert [p["step"] for p in seen[:3]] == ["reading", "research", "drafting"]
    assert seen[2]["done"] == [] and seen[-1]["done"] == ["claude_code", "mistral", "openai"]
    assert all(p["written"] and p["total"] == 2 for p in seen)
    assert store.get(opp_id).get("progress") is None, "cleared when the job is ready"
    assert real(opp_id, "another-batch", {"step": "drafting"}) is False, "only under the lease"


def _batches_out(monkeypatch, waiting):
    """Fixture clients whose vendors in ``waiting`` answer the draft call with a batch still out."""
    real = fake_get_client_factory()

    def get_client(vendor, *, user_data=None):
        client = real(vendor, user_data=user_data)
        if client.vendor in waiting:
            answer = client.call

            def call(model_role, *args, **kwargs):
                if getattr(model_role, "value", model_role) == "letter_draft":
                    raise batch_api.BatchPending(f"{client.vendor} batch still out")
                return answer(model_role, *args, **kwargs)

            client.call = call
        return client

    patch_everywhere(monkeypatch, client_module.get_client, get_client)


def test_batch_letters_make_a_job_wait_then_half_ready_then_ready(opportunity_store, fakes, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    monkeypatch.setattr(batch_api, "LOG_DIR", tmp_path)
    store = opportunity_store
    vendors = ["claude_code", "mistral", "deepseek", "gemini", "openai"]
    opp_id = _seed(store)

    # Both batch letters out, three letters back: the job waits in drafting without a lease.
    _batches_out(monkeypatch, {"gemini", "openai"})
    report = batch.run_captured(store, USER, cli_vendors=vendors, spending_check=None)
    assert report == [{"id": opp_id, "status": ops.DRAFTING, "vendors_done": ["claude_code", "mistral", "deepseek"], "vendors_failed": {}, "vendors_pending": ["gemini", "openai"]}]
    opp = store.get(opp_id)
    assert opp["lease"] is None and opp["progress"]["step"] == "batch"

    # Next wake: Gemini's batch answered, OpenAI's not yet: four letters, half ready.
    _batches_out(monkeypatch, {"openai"})
    batch.collect_batches(store, USER, "wake-2", cli_vendors=vendors)
    opp = store.get(opp_id)
    assert opp["status"] == ops.READY and opp["vendors_pending"] == ["openai"] and opp["progress"] is None
    assert set(opp["vendors_done"]) == {"claude_code", "mistral", "deepseek", "gemini"}
    batch.main(["status"], store=store)
    assert "half ready 1" in capsys.readouterr().out

    # The wake after: OpenAI's letter too, nothing pending, the finished vendors not drafted again.
    fakes()
    FakeClient.calls.clear()
    batch.collect_batches(store, USER, "wake-3", cli_vendors=vendors)
    opp = store.get(opp_id)
    assert opp["status"] == ops.READY and opp["vendors_pending"] == [] and len(opp["vendors_done"]) == 5
    assert {c["vendor"] for c in FakeClient.calls if c["role"] == "letter_plan"} == {"openai"}
    assert batch.collect_batches(store, USER, "wake-4", cli_vendors=vendors) == []


def test_missing_cv_fails_the_job_with_a_reason(opportunity_store, fakes):
    fakes(profile={"cv_revisions": []})
    store = opportunity_store
    opp_id = _seed(store)
    batch.run_captured(store, USER, cli_vendors=["openai"], spending_check=None)
    opp = store.get(opp_id)
    assert opp["status"] == ops.FAILED
    assert "No CV" in opp["vendors_failed"]["batch"]
    assert FakeClient.calls == []


def test_max_jobs_and_dry_run(opportunity_store, fakes):
    store = opportunity_store
    ids = [_seed(store, url=f"https://example.com/jobs/{i}", text=f"{JOB_TEXT} #{i}") for i in range(3)]
    preview = batch.run_captured(store, USER, max_jobs=2, dry_run=True)
    assert [p["id"] for p in preview] and all(p["dry_run"] for p in preview)
    assert all(store.get(i)["status"] == ops.CAPTURED for i in ids)
    report = batch.run_captured(store, USER, max_jobs=2, cli_vendors=["openai"], spending_check=None)
    assert len(report) == 2
    assert sorted(store.get(i)["status"] for i in ids) == [ops.CAPTURED, ops.READY, ops.READY]


def test_status_line(opportunity_store, fakes, capsys):
    store = opportunity_store
    store.upsert_proposed(USER, url="https://example.com/p")
    _seed(store)
    batch.run_captured(store, USER, cli_vendors=["openai"], spending_check=None)
    batch.main(["status"], store=store)
    line = capsys.readouterr().out.strip()
    assert line.startswith("proposed 1 · waiting for text 0 · captured 0 · ready 1 (")
    assert "questions)" in line


def test_seed_command(opportunity_store, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("LW_USER_ID", USER)
    text = tmp_path / "job.txt"
    text.write_text(JOB_TEXT, encoding="utf-8")
    batch.main(["seed", "--url", JOB_URL, "--text-file", str(text)], store=opportunity_store)
    out = json.loads(capsys.readouterr().out)
    assert opportunity_store.get(out["id"])["status"] == ops.CAPTURED


def test_requested_vendors_and_fit_summary(monkeypatch):
    # The job's own list (the phone's) is ignored; --vendors overrides the rule.
    assert batch.requested_vendors({"vendors_requested": ["openai"]}, ["gemini", "bogus", "gemini"]) == ["gemini"]
    # Anthropic is one vendor: in the batch it is Claude Code, never the API.
    assert batch.requested_vendors({}, ["anthropic", "openai", "claude_code"]) == ["claude_code", "openai"]
    # The rule: the installed subscription vendors, Mistral, and the job's pair from the pool.
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    monkeypatch.setattr("letter_writer.clients.cursor.cursor_binary", lambda: "/usr/bin/cursor-agent")
    picked = batch.requested_vendors({"id": "job-1", "vendors_requested": ["openai"]}, None)
    assert picked[:3] == ["claude_code", "cursor", "mistral"] and tuple(picked[3:]) in batch.PAIRS
    assert batch.requested_vendors({"id": "job-1"}, None) == picked, "the same pair on every wake"
    # The pairs take turns across jobs.
    pairs = [tuple(batch.default_vendors(f"job-{i}")[3:]) for i in range(60)]
    assert {p: pairs.count(p) > 10 for p in batch.PAIRS} == {p: True for p in batch.PAIRS}
    monkeypatch.setattr("letter_writer.clients.cursor.cursor_binary", lambda: None)
    assert batch.requested_vendors({"id": "job-1"}, None) == ["claude_code", "mistral", *picked[3:]]
    summary = batch.fit_summary(
        {
            "competences": {
                "Rust": {"need": "critical", "level": "Newbie"},
                "C++": {"need": "critical", "level": "Senior professional"},
                "Go": {"need": "nice to have", "level": "Newbie"},
                "CUDA": {"need": "expected", "level": "Professional"},
            }
        }
    )
    assert summary == {"matched": ["C++", "CUDA"], "gaps": ["Rust"]}


def test_fallback_vendors_order(monkeypatch):
    # The installed subscription vendors, Mistral, the pair pool, then the rest; anthropic is
    # never listed (the batch runs it as claude_code), nor grok while Cursor runs it, and tried
    # vendors are skipped.
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    monkeypatch.setattr("letter_writer.clients.cursor.cursor_binary", lambda: "/usr/bin/cursor-agent")
    assert batch.fallback_vendors([]) == ["claude_code", "cursor", "mistral", "gemini", "openai", "deepseek", "local"]
    assert batch.fallback_vendors(["openai", "claude_code", "anthropic"]) == ["cursor", "mistral", "gemini", "deepseek", "local"]
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: None)
    monkeypatch.setattr("letter_writer.clients.cursor.cursor_binary", lambda: None)
    assert batch.fallback_vendors([]) == ["mistral", "gemini", "openai", "deepseek", "grok", "local"]
    assert batch.fallback_vendors(["openai", "gemini", "mistral", "grok", "deepseek", "local"]) == []


def test_user_id_comes_from_the_flag_the_env_or_the_only_profile(monkeypatch):
    monkeypatch.delenv("LW_USER_ID", raising=False)
    one = lambda: [{"id": "only-sub"}]
    two = lambda: [{"id": "a"}, {"id": "b"}]
    assert batch.user_id_from_env(profiles=one) == "only-sub"
    assert batch.user_id_from_env("explicit", profiles=two) == "explicit"
    with pytest.raises(SystemExit, match="2 profiles"):
        batch.user_id_from_env(profiles=two)
    monkeypatch.setenv("LW_USER_ID", "from-env")
    assert batch.user_id_from_env(profiles=two) == "from-env"


def test_list_profiles_reads_personal_data(emulator_db):
    import uuid

    col = emulator_db.collection(f"personal_data_{uuid.uuid4().hex[:8]}")
    col.document("sub-1").set({"cv_revisions": [{"content": "CV"}], "updated_at": "2026-10-01"})
    assert batch.list_profiles(col) == [{"id": "sub-1", "cv_revisions": 1, "updated_at": "2026-10-01"}]


def test_host_defaults_never_override_explicit_settings(tmp_path):
    env = {}
    batch.apply_host_defaults(env)
    assert env["OLLAYA_BASE_URL"] == "http://127.0.0.1:11435"
    assert env["FIRESTORE_DATABASE"] == "letter"
    assert env.get("GOOGLE_APPLICATION_CREDENTIALS", "").endswith("gcloud-credentials.json") or not (batch.REPO_ROOT / "gcloud-credentials.json").exists()
    env = {"OLLAYA_BASE_URL": "http://ollaya:11435", "GOOGLE_APPLICATION_CREDENTIALS": "/x.json", "FIRESTORE_DATABASE": "other"}
    batch.apply_host_defaults(env)
    assert env == {"OLLAYA_BASE_URL": "http://ollaya:11435", "GOOGLE_APPLICATION_CREDENTIALS": "/x.json", "FIRESTORE_DATABASE": "other"}
    env = {"LW_OLLAYA_BASE_URL": "http://box:11435"}
    batch.apply_host_defaults(env)
    assert env["OLLAYA_BASE_URL"] == "http://box:11435"


# --- contract with the Android app -----------------------------------------------------------

SESSION_FIXTURE = Path(__file__).parent / "tests" / "fixtures" / "opportunity_session.json"


class _CapturingStore:
    def __init__(self):
        self.saved = None

    def load_state(self, opp_id, user_id=None):
        return None

    def save_state(self, opp_id, session):
        from letter_writer.firestore_store import firestore_safe_for_write

        self.saved = firestore_safe_for_write({k: v for k, v in session.items() if k != "cv_text"})


def _shape(value):
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return type(value).__name__


def test_session_fixture_matches_what_the_batch_writes(fakes):
    """``opportunity_session.json`` is what the phone's PipelineSessionTest reads.
    Regenerate with LW_UPDATE_FIXTURES=1 when the session shape changes on purpose."""
    import os

    store = _CapturingStore()
    opp = {"id": "fixture-opportunity", "url": JOB_URL, "capture": {"text": JOB_TEXT, "via": "extension"}}
    fakes({"gemini": {"letter_plan"}})  # the fallback vendor that errors, so a third letter is drafted
    fields = batch.process_opportunity(store, opp, user_id=USER, vendors=["openai", "claude_code"], spending_check=None)
    produced = {
        "opportunity": {
            "user_id": USER,
            "status": fields["status"],
            "url": "https://www.jobs.ch/de/stellenangebote/detail/11111111-2222-4333-8444-555555555555",
            "vendors_done": fields["vendors_done"],
            "vendors_failed": {"gemini": "fake failure for the fixture"},
            "input_needed_count": fields["input_needed_count"],
            "fit_summary": fields["fit_summary"],
        },
        "state": store.saved,
    }
    if os.environ.get("LW_UPDATE_FIXTURES") == "1":
        SESSION_FIXTURE.write_text(json.dumps(produced, indent=1, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    committed = json.loads(SESSION_FIXTURE.read_text(encoding="utf-8"))
    assert _shape(committed["state"]) == _shape(json.loads(json.dumps(produced["state"], default=str)))
    assert committed["opportunity"]["vendors_done"] == ["openai", "claude_code", "mistral"]


def test_detach_restarts_the_same_command_in_its_own_session(monkeypatch, tmp_path):
    monkeypatch.setattr(batch, "REPO_ROOT", tmp_path)
    started = {}

    class FakeProc:
        pid = 4242

    def fake_popen(cmd, **kwargs):
        started.update(cmd=cmd, **kwargs)
        return FakeProc()

    out = batch.detach_run_captured(["--user-id", "u", "run-captured", "--max-jobs", "3", "--detach"], popen=fake_popen)
    assert started["cmd"][1:] == ["-m", "letter_writer.batch", "--user-id", "u", "run-captured", "--max-jobs", "3"]
    import os

    assert (started["creationflags"] if os.name == "nt" else started["start_new_session"]) and started["cwd"] == str(tmp_path)
    assert out["detached"] == 4242 and out["log"].startswith("temp/opportunities/batch-")
    assert (tmp_path / "temp" / "opportunities" / "batch.pid").read_text() == "4242"


def test_detach_does_not_start_a_second_batch(monkeypatch, tmp_path):
    import os

    monkeypatch.setattr(batch, "REPO_ROOT", tmp_path)
    pid_dir = tmp_path / "temp" / "opportunities"
    pid_dir.mkdir(parents=True)
    (pid_dir / "batch.pid").write_text(str(os.getpid()))
    out = batch.detach_run_captured(["run-captured", "--detach"], popen=lambda *a, **k: pytest.fail("started twice"))
    assert out == {"already_running": os.getpid()}


# --- daemon: rate, rolling cap, archive --------------------------------------------------------


def _seed_many(store, n, start=0):
    return [_seed(store, url=f"https://example.com/jobs/{start + i}", text=f"{JOB_TEXT} #{start + i}") for i in range(n)]


def test_rate_captured_moves_jobs_to_rated_with_the_fit_score(opportunity_store, fakes):
    store = opportunity_store
    opp_id = _seed(store)
    report = batch.rate_captured(store, USER, spending_check=None)
    assert len(report) == 1 and report[0]["id"] == opp_id and report[0]["status"] == ops.RATED
    assert report[0]["fit_score"] == pytest.approx(3.5, abs=0.1)

    opp = store.get(opp_id)
    assert opp["status"] == ops.RATED
    assert opp["fit_score"] == pytest.approx(3.5, abs=0.1)
    assert opp["fit_summary"]["matched"] == ["FixtureStack"]
    assert ops.as_utc(opp["fit_rated_at"]) is not None
    # Title, company and location are filled in from the extraction.
    assert opp["company"] == "FAKE Fixture Works" and opp["title"] == "FAKE Fixture Engineer"
    # The extraction is stored, so the later drafting pays for it once.
    state = store.load_state(opp_id)
    assert state["capture_fingerprint"] and state["vendors"] == {}
    assert state["metadata"]["common"]["competences"]["FixtureStack"]["level"] == "Professional"


def test_rate_proposed_text_rates_text_bearing_proposals_without_changing_status(opportunity_store, fakes):
    store = opportunity_store
    text_id, _ = store.upsert_proposed(USER, url="https://example.com/jobs/text", text=JOB_TEXT, via="alert")
    bare_id, _ = store.upsert_proposed(USER, url="https://example.com/jobs/bare", via="alert")
    report = batch.rate_proposed_text(store, USER, spending_check=None)
    assert [r["id"] for r in report] == [text_id]
    assert report[0]["status"] == ops.PROPOSED and report[0]["fit_score"] == pytest.approx(3.5, abs=0.1)

    opp = store.get(text_id)
    assert opp["status"] == ops.PROPOSED
    assert opp["fit_score"] == pytest.approx(3.5, abs=0.1)
    assert opp["fit_summary"]["matched"] == ["FixtureStack"]
    assert ops.as_utc(opp["fit_rated_at"]) is not None
    assert store.load_state(text_id)["capture_fingerprint"]
    # A bare proposal (no text) stays unrated, and a second pass has nothing to do.
    assert store.get(bare_id).get("fit_score") is None
    assert batch.rate_proposed_text(store, USER, spending_check=None) == []


def test_proposed_rating_is_reused_when_the_job_is_queued(opportunity_store, fakes, monkeypatch):
    store = opportunity_store
    opp_id, _ = store.upsert_proposed(USER, url=JOB_URL, text=JOB_TEXT, via="alert")
    batch.rate_proposed_text(store, USER, spending_check=None)
    store.approve(opp_id, user_id=USER)
    assert store.get(opp_id)["status"] == ops.CAPTURED

    import letter_writer_server.api.extract_pipeline as extract_pipeline

    def boom(*args, **kwargs):
        raise AssertionError("extraction ran again for an already-rated job")

    monkeypatch.setattr(extract_pipeline, "run_capture_extract", boom)
    report = batch.rate_captured(store, USER, spending_check=None)
    assert report[0]["status"] == ops.RATED and report[0]["fit_score"] == pytest.approx(3.5, abs=0.1)
    assert store.get(opp_id)["status"] == ops.RATED


def test_run_cycle_rates_proposed_with_text_but_does_not_draft_it(opportunity_store, fakes):
    store = opportunity_store
    opp_id, _ = store.upsert_proposed(USER, url=JOB_URL, text=JOB_TEXT, via="alert")
    report = batch.run_cycle(store, USER, daily_cap=5, cli_vendors=["openai"], spending_check=None)
    assert [r["id"] for r in report["proposed_rated"]] == [opp_id]
    opp = store.get(opp_id)
    assert opp["status"] == ops.PROPOSED and opp["fit_score"] == pytest.approx(3.5, abs=0.1)
    assert report["picked"] == [] and report["drafted"] == []


def test_run_cycle_drafts_only_the_best_under_the_rolling_cap(opportunity_store, fakes):
    store = opportunity_store
    ids = _seed_many(store, 7)
    report = batch.run_cycle(store, USER, daily_cap=5, cli_vendors=["openai"], spending_check=None)
    assert len(report["rated"]) == 7
    assert len(report["picked"]) == 5 and len(report["drafted"]) == 5
    assert report["cap"] == {"daily_cap": 5, "processed_last_24h": 5}
    statuses = [store.get(i)["status"] for i in ids]
    assert statuses.count(ops.READY) == 5 and statuses.count(ops.RATED) == 2
    assert all(ops.as_utc(store.get(i)["processed_at"]) is not None for i in ids if store.get(i)["status"] == ops.READY)

    # The cap is rolling: with 5 drafted in the last 24 hours, the next cycle drafts nothing.
    more = _seed_many(store, 2, start=7)
    report = batch.run_cycle(store, USER, daily_cap=5, cli_vendors=["openai"], spending_check=None)
    assert len(report["rated"]) == 2 and report["picked"] == [] and report["drafted"] == []
    assert all(store.get(i)["status"] == ops.RATED for i in more)

    # Once the window rolls past the first five, all four remaining rated jobs go.
    for i in ids:
        if store.get(i)["status"] == ops.READY:
            store._ref(i).update({"processed_at": datetime.now(timezone.utc) - timedelta(hours=25)})
    report = batch.run_cycle(store, USER, daily_cap=5, cli_vendors=["openai"], spending_check=None)
    assert [r["status"] for r in report["drafted"]] == [ops.READY] * 4
    assert all(store.get(i)["status"] == ops.READY for i in ids + more)


def test_user_fit_override_decides_which_rated_job_is_drafted(opportunity_store, fakes):
    store = opportunity_store
    ids = _seed_many(store, 3)
    batch.rate_captured(store, USER, spending_check=None)
    store.set_fit_score(ids[0], 2.0, user_id=USER)
    store.set_fit_score(ids[2], 5.0, user_id=USER)
    report = batch.run_cycle(store, USER, daily_cap=1, cli_vendors=["openai"], spending_check=None)
    assert report["picked"] == [ids[2]]
    assert store.get(ids[2])["status"] == ops.READY
    assert store.get(ids[0])["status"] == ops.RATED and store.get(ids[1])["status"] == ops.RATED


def test_archive_sweep_and_reenable(opportunity_store, fakes):
    store = opportunity_store
    ids = _seed_many(store, 2)
    batch.rate_captured(store, USER, spending_check=None)
    for i in ids:
        store._ref(i).update({"fit_rated_at": datetime.now(timezone.utc) - timedelta(days=4)})
    archived = batch.archive_expired(store, USER, 3)
    assert {a["id"] for a in archived} == set(ids)
    assert all(store.get(i)["status"] == ops.ARCHIVED for i in ids)
    assert ops.as_utc(store.get(ids[0])["archived_at"]) is not None

    # Archived jobs are never selected nor drafted again.
    assert batch.select_for_drafting(store, USER, 5) == []
    report = batch.run_cycle(store, USER, daily_cap=5, cli_vendors=["openai"], spending_check=None)
    assert report["drafted"] == [] and report["picked"] == []

    # The user re-enables one, changing its fit estimate; the other stays archived.
    doc = store.set_status(ids[0], ops.RATED, from_states=[ops.ARCHIVED], user_id=USER, fields={"fit_score_user": 4.9, "fit_rated_at": datetime.now(timezone.utc)})
    assert doc["status"] == ops.RATED and doc["fit_score_user"] == 4.9
    report = batch.run_cycle(store, USER, daily_cap=5, cli_vendors=["openai"], spending_check=None)
    assert [r["id"] for r in report["drafted"]] == [ids[0]]
    assert store.get(ids[1])["status"] == ops.ARCHIVED


def test_run_cycle_dry_run_changes_nothing(opportunity_store, fakes):
    store = opportunity_store
    opp_id = _seed(store)
    report = batch.run_cycle(store, USER, daily_cap=5, cli_vendors=["openai"], spending_check=None, dry_run=True)
    assert report["rated"][0]["dry_run"] is True
    assert report["picked"] == [] and report["drafted"] == []
    assert store.get(opp_id)["status"] == ops.CAPTURED


def test_rating_pass_defers_when_the_spending_limit_blocks(opportunity_store, fakes):
    store = opportunity_store
    opp_id = _seed(store)
    report = batch.rate_captured(store, USER, spending_check=lambda user_id: "over the daily limit")
    assert report == [{"id": opp_id, "status": ops.CAPTURED, "deferred": "over the daily limit"}]
    assert store.get(opp_id)["status"] == ops.CAPTURED


def test_rating_pass_fails_a_job_without_cv(opportunity_store, fakes):
    fakes(profile={"cv_revisions": []})
    store = opportunity_store
    opp_id = _seed(store)
    report = batch.rate_captured(store, USER, spending_check=None)
    assert report[0]["status"] == ops.FAILED
    assert "No CV" in store.get(opp_id)["vendors_failed"]["batch"]


def test_drafting_reuses_the_extraction_the_rating_pass_paid_for(opportunity_store, fakes):
    store = opportunity_store
    opp_id = _seed(store)
    batch.rate_captured(store, USER, spending_check=None)
    extraction_calls = [c for c in FakeClient.calls if c["role"] == "extraction"]
    assert extraction_calls and not fakes.research_calls
    report = batch.run_cycle(store, USER, daily_cap=5, cli_vendors=["openai"], spending_check=None)
    assert report["drafted"][0]["status"] == ops.READY
    # No second extraction; the one company research happens at drafting, not at rating.
    assert [c for c in FakeClient.calls if c["role"] == "extraction"] == extraction_calls
    assert len(fakes.research_calls) == 1
    state = store.load_state(opp_id)
    assert state["vendors"]["openai"]["final_letter"].startswith("[openai]")


def test_daemon_loops_with_a_sleep_between_cycles(opportunity_store, fakes):
    store = opportunity_store
    slept = []
    reports = batch.run_daemon(
        store, USER, interval_hours=3, cycles=2, sleep=slept.append,
        daily_cap=5, cli_vendors=["openai"], spending_check=None,
    )
    assert len(reports) == 2
    assert len(slept) == 1 and 3 * 3600 - 120 < slept[0] <= 3 * 3600


def test_daemon_once_command(opportunity_store, fakes, capsys, monkeypatch):
    # The CLI uses the default spending check; in tests cost analytics are unavailable (503),
    # which would defer the rating, so let it pass.
    monkeypatch.setattr("letter_writer_server.api.cost_utils.spending_limit_error", lambda user_id, session=None: None)
    store = opportunity_store
    _seed(store)
    batch.main(["daemon", "--once", "--daily-cap", "1", "--vendors", "openai"], store=store)
    out = json.loads(capsys.readouterr().out)
    assert out["cap"]["daily_cap"] == 1 and len(out["drafted"]) == 1
    assert out["drafted"][0]["status"] == ops.READY


# --- parallel jobs ---------------------------------------------------------------------------


def test_jobs_are_drafted_in_parallel(opportunity_store, fakes, monkeypatch):
    store = opportunity_store
    ids = [_seed(store, url=f"https://example.com/jobs/p{i}", text=f"{JOB_TEXT} p{i}") for i in range(2)]
    both_in = threading.Barrier(2, timeout=10)  # breaks (and fails the run) if the jobs ran one after the other

    def drafting(store_, opp, owner, user_id, **kwargs):
        both_in.wait()
        return {"id": opp["id"], "status": ops.READY}

    monkeypatch.setattr(batch, "_draft_claimed", drafting)
    report = batch.run_captured(store, USER, max_jobs=2, parallel_jobs=2, spending_check=None)
    assert sorted(r["id"] for r in report) == sorted(ids)


def test_each_parallel_job_counts_only_its_own_subscription_spend():
    from letter_writer import headless
    from letter_writer.clients import claude_code

    def one_job(_):
        spent = claude_code.job_spend()
        # Two vendor threads of this job spend 0.5 each, while the other job does the same.
        headless.run_vendors_parallel({}, ["a", "b"], lambda vendor, sess: claude_code._add_spend(0.5), "k")
        return spent[0]

    assert batch._in_parallel([1, 2], one_job, 2) == [1.0, 1.0]


def test_one_vendor_drafts_for_at_most_vendor_parallel_jobs_jobs_at_once():
    slot = batch._vendor_slot("fixture-vendor")
    assert slot is batch._vendor_slot("fixture-vendor")
    for _ in range(batch.VENDOR_PARALLEL_JOBS):
        assert slot.acquire(blocking=False)
    assert not slot.acquire(blocking=False)
    for _ in range(batch.VENDOR_PARALLEL_JOBS):
        slot.release()
