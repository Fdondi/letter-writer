"""Letters through the vendors' batch APIs (half price, answered within 24 hours), for the
opportunity batch only.

A vendor in batch mode drafts across several daemon wakes. Every model call of its run is logged
per job and vendor (``temp/opportunities/replay/<job>.<vendor>.json``), and each wake replays the
run from the start: a logged call returns its logged answer at no cost, so the prompts after it
come out the same. Only the letter calls (draft and rewrite, marked with :func:`letter_call`) go
to the batch API: the first replay that reaches one submits it, later ones poll it, and while it
runs :class:`BatchPending` stops the vendor's run until the next wake. The log keeps each batch's
submitted / started / completed times for the stats.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
LOG_DIR = REPO_ROOT / "temp" / "opportunities" / "replay"
BATCH_VENDORS = frozenset({"openai", "gemini"})
DEADLINE = timedelta(hours=24)
DISCOUNT = 0.5  # both batch APIs bill half the realtime price


class BatchPending(BaseException):
    """A letter call is waiting for its batch; the vendor's run resumes on the next wake.
    A BaseException, so the pipeline's ``except Exception`` retries and wrappers let it through."""


class BatchFailed(BaseException):
    """The batch failed, expired, or gave no answer within :data:`DEADLINE`. A BaseException too,
    so the draft's retry loop does not submit another batch and wait another day."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Any) -> Optional[str]:
    """Provider timestamps (unix seconds or datetimes) as ISO strings."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value, timezone.utc)
    return value.isoformat() if isinstance(value, datetime) else str(value)


def log_path(job_id: str, vendor: str) -> Path:
    return LOG_DIR / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', job_id)}.{vendor}.json"


class CallLog:
    """The logged calls of one vendor's run for one job, written to disk on every change."""

    def __init__(self, job_id: str, vendor: str) -> None:
        self.vendor = vendor
        self.path = log_path(job_id, vendor)
        self._lock = threading.Lock()
        self._seen: Counter = Counter()
        try:
            self.entries: Dict[str, Dict[str, Any]] = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.entries = {}

    def key(self, payload: Any) -> str:
        """Content key of a call; the n-th identical call in a run (a retry after a bad answer)
        gets its own key, so a replay does not hand the bad answer back forever."""
        base = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]
        with self._lock:
            self._seen[base] += 1
            return f"{base}#{self._seen[base]}"

    def get(self, key: str) -> Dict[str, Any]:
        with self._lock:
            return dict(self.entries.get(key) or {})

    def put(self, key: str, **fields: Any) -> None:
        with self._lock:
            self.entries[key] = {**(self.entries.get(key) or {}), **fields}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.entries, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)

    def total_cost(self) -> float:
        with self._lock:
            return round(sum(float(e.get("cost") or 0.0) for e in self.entries.values()), 6)

    def batches(self) -> List[Dict[str, Any]]:
        """Every batch submitted in this run (retries included), for the job's stats."""
        with self._lock:
            out = []
            for entry in self.entries.values():
                for b in entry.get("batches") or []:
                    out.append({"vendor": self.vendor, "role": entry.get("role"), **b})
            return sorted(out, key=lambda b: str(b.get("submitted_at") or ""))


_log: ContextVar[Optional[CallLog]] = ContextVar("batch_call_log", default=None)
_letter: ContextVar[bool] = ContextVar("batch_letter_call", default=False)
_request: ContextVar[Optional[Tuple[CallLog, str]]] = ContextVar("batch_request", default=None)


@contextmanager
def replaying(job_id: str, vendor: str) -> Iterator[CallLog]:
    """Run one vendor's drafting for ``job_id`` in batch mode (in that vendor's thread)."""
    log = CallLog(job_id, vendor)
    token = _log.set(log)
    try:
        yield log
    finally:
        _log.reset(token)


@contextmanager
def letter_call() -> Iterator[None]:
    """Marks the model call inside as a letter (draft or rewrite): batched in batch mode."""
    token = _letter.set(True)
    try:
        yield
    finally:
        _letter.reset(token)


def wrap(client: Any, vendor: str) -> Any:
    """``client`` as a :class:`ReplayClient` when this thread drafts ``vendor`` in batch mode."""
    log = _log.get()
    return ReplayClient(client, log) if log is not None and log.vendor == vendor else client


def batch_request() -> Optional[Tuple[CallLog, str]]:
    """Set while a vendor client sends a letter call that must go to its batch API."""
    return _request.get()


def replay_annotations(feedback: Dict[str, Any], letter: str, annotate: Callable[[Dict[str, Any], str], Any]) -> None:
    """``annotate(feedback, letter)`` (Laya's verdicts on the comments), run once in batch mode:
    its ``laya_*`` fields are logged and put back on the same comments in later replays, so the
    rewrite prompt (which leaves out comments Laya rejected) is the same on every wake, whether
    or not Ollaya is up then. Comments are matched by text: their ids are new on every run."""
    log = _log.get()
    if log is None:
        annotate(feedback, letter)
        return
    items = [(cat, it) for cat, its in feedback.items() if isinstance(its, list) for it in its if isinstance(it, dict)]
    key = log.key(["laya", letter, [(cat, it.get("type"), it.get("observation")) for cat, it in items]])
    saved = log.get(key).get("laya")
    if saved is None:
        annotate(feedback, letter)
        log.put(key, laya=[{k: v for k, v in it.items() if k.startswith("laya_")} for _, it in items])
        return
    for (_, it), fields in zip(items, saved):
        it.update(fields)


class ReplayClient:
    """Answers logged calls from the log; sends the others through the wrapped client and logs
    them. Attribute reads and writes (cost counters) go to the wrapped client."""

    def __init__(self, inner: Any, log: CallLog) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_log", log)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._inner, name, value)

    def call(self, model_role: Any, system: str, user_messages: List[str], **kwargs: Any) -> str:
        inner, log = self._inner, self._log
        role = getattr(model_role, "value", model_role)
        key = log.key([str(role), system, list(user_messages or []), kwargs])
        entry = log.get(key)
        if "output" in entry:
            return entry["output"]  # paid for on the wake that made the call
        letter = _letter.get()
        before = float(getattr(inner, "total_cost", 0.0) or 0.0)
        token = _request.set((log, key) if letter else None)
        try:
            if letter and "role" not in entry:
                log.put(key, role=str(role))
            output = inner.call(model_role, system, user_messages, **kwargs)
        finally:
            _request.reset(token)
        cost = float(getattr(inner, "total_cost", 0.0) or 0.0) - before
        if letter:
            cost *= DISCOUNT
            inner.total_cost = before + cost
        log.put(key, output=output, cost=cost)
        return output


# --- submit / poll -------------------------------------------------------------------------------


def _submit_or_poll(
    vendor: str,
    submit: Callable[[], str],
    poll: Callable[[str], Tuple[Any, Dict[str, Any]]],
    cancel: Optional[Callable[[str], None]] = None,
) -> Any:
    """The answer of this letter call's batch: submits it on the first replay (then
    :class:`BatchPending`), polls it on the later ones. A failed or late batch raises
    :class:`BatchFailed` and is forgotten, so a retried job submits a new one."""
    log, key = _request.get() or (None, "")
    if log is None:
        raise RuntimeError("batch call outside a replayed letter call")
    entry = log.get(key)
    batches: List[Dict[str, Any]] = list(entry.get("batches") or [])
    current = batches[-1] if batches and batches[-1].get("status") not in ("failed", "timeout") and not batches[-1].get("completed") else None
    if current is None:
        batch_id = submit()
        batches.append({"batch_id": batch_id, "submitted_at": _now().isoformat(), "status": "submitted"})
        log.put(key, batches=batches)
        raise BatchPending(f"{vendor} batch {batch_id} submitted")
    batch_id = current["batch_id"]
    try:
        answer, times = poll(batch_id)
    except BatchFailed as exc:
        current.update(status="failed", error=str(exc)[:500])
        log.put(key, batches=batches)
        raise
    current.update({k: v for k, v in times.items() if v is not None})
    if answer is not None:
        current["completed"] = True
        log.put(key, batches=batches)
        return answer
    if _now() - datetime.fromisoformat(current["submitted_at"]) > DEADLINE:
        current["status"] = "timeout"
        log.put(key, batches=batches)
        if cancel is not None:
            try:
                cancel(batch_id)
            except Exception:  # it may finish anyway; nothing reads it then
                pass
        raise BatchFailed(f"{vendor} batch {batch_id} gave no answer within {DEADLINE.total_seconds() / 3600:g} hours")
    log.put(key, batches=batches)
    raise BatchPending(f"{vendor} batch {batch_id} is {current.get('status')}")


def openai_create(client: Any, request: Dict[str, Any]) -> Any:
    """``client.chat.completions.create(**request)`` through the Batch API."""
    from openai.types.chat import ChatCompletion

    def submit() -> str:
        line = {"custom_id": "letter", "method": "POST", "url": "/v1/chat/completions", "body": request}
        upload = client.files.create(file=("letter.jsonl", (json.dumps(line) + "\n").encode("utf-8")), purpose="batch")
        return client.batches.create(input_file_id=upload.id, endpoint="/v1/chat/completions", completion_window="24h").id

    def poll(batch_id: str) -> Tuple[Any, Dict[str, Any]]:
        b = client.batches.retrieve(batch_id)
        times = {
            "status": b.status,
            "started_at": _iso(b.in_progress_at),
            "completed_at": _iso(b.completed_at or b.failed_at or b.expired_at or b.cancelled_at),
        }
        if b.status in ("failed", "expired", "cancelled"):
            raise BatchFailed(f"OpenAI batch {batch_id} {b.status}: {b.errors}")
        if b.status != "completed":
            return None, times
        if not b.output_file_id:
            detail = client.files.content(b.error_file_id).text[:500] if b.error_file_id else "no output"
            raise BatchFailed(f"OpenAI batch {batch_id} completed without an answer: {detail}")
        row = json.loads(client.files.content(b.output_file_id).text.splitlines()[0])
        response = row.get("response") or {}
        if response.get("status_code") != 200:
            raise BatchFailed(f"OpenAI batch {batch_id}: {row.get('error') or response.get('body')}"[:500])
        return ChatCompletion.model_validate(response["body"]), times

    return _submit_or_poll("openai", submit, poll)


def gemini_generate(client: Any, *, model: str, config: Any, contents: Any) -> Any:
    """``client.models.generate_content(...)`` through the Batch API (inline request)."""
    from google.genai import types

    def submit() -> str:
        job = client.batches.create(model=model, src=[types.InlinedRequest(contents=contents, config=config)])
        return job.name

    def poll(name: str) -> Tuple[Any, Dict[str, Any]]:
        job = client.batches.get(name=name)
        state = job.state.name if job.state is not None else "JOB_STATE_UNSPECIFIED"
        times = {"status": state, "started_at": _iso(job.start_time), "completed_at": _iso(job.end_time)}
        if state in ("JOB_STATE_FAILED", "JOB_STATE_CANCELLED", "JOB_STATE_EXPIRED"):
            raise BatchFailed(f"Gemini batch {name} {state}: {job.error}")
        if state not in ("JOB_STATE_SUCCEEDED", "JOB_STATE_PARTIALLY_SUCCEEDED"):
            return None, times
        responses = (job.dest.inlined_responses if job.dest is not None else None) or []
        if not responses or responses[0].error is not None or responses[0].response is None:
            raise BatchFailed(f"Gemini batch {name} gave no answer: {responses[0].error if responses else 'empty'}")
        return responses[0].response, times

    return _submit_or_poll("gemini", submit, poll, cancel=lambda name: client.batches.cancel(name=name))
