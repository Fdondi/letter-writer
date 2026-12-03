"""``/api/opportunities``: triage alert proposals, attach postings, open drafted letters.

OPPORTUNITY_PIPELINE_PLAN.md §4.6. The desktop batch writes the drafts; these endpoints move jobs
between the states the user owns and load a ready job into the cookie session, like a restore.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from letter_writer import fit_score as fit_scores
from letter_writer import opportunity_store as ops
from letter_writer.firestore_store import get_user_data
from letter_writer.headless import latest_cv_text
from letter_writer.session_store import log_user_input_event, set_current_request
from letter_writer_server.core.harness import get_fixtures_dir, is_harness_mode
from letter_writer_server.core.session import Session, get_session, require_auth
from letter_writer_server.core import work_slots
from letter_writer_server.core.session_backup import apply_backup_to_session_dict

router = APIRouter(dependencies=[Depends(require_auth)])
logger = logging.getLogger(__name__)

# Session key naming the opportunity the open letter came from; saving the letter marks it done.
SESSION_OPPORTUNITY_KEY = work_slots.OPPORTUNITY_KEY

_store: Optional[ops.OpportunityStore] = None
_harness_store: Optional["HarnessOpportunityStore"] = None


class HarnessOpportunityStore:
    """UI harness (no Firestore): the synthetic jobs in ``ui-harness/fixtures/opportunities/``,
    read-only. Every job belongs to whoever is signed in."""

    def __init__(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        self._items = {o["id"]: o for o in data.get("opportunities") or []}
        self._states = data.get("states") or {}

    def list_for_user(self, user_id: str, statuses=None) -> List[Dict[str, Any]]:
        return [{**o, "user_id": user_id} for o in self._items.values() if not statuses or o.get("status") in statuses]

    def count_by_status(self, user_id: str) -> Dict[str, int]:
        counts = {s: 0 for s in ops.STATUSES}
        for o in self._items.values():
            counts[o.get("status")] = counts.get(o.get("status"), 0) + 1
        return counts

    def page_for_user(self, user_id: str, statuses, limit: int, after: Optional[str] = None):
        items = sorted(self.list_for_user(user_id, statuses), key=lambda o: str(o.get("updated_at") or ""), reverse=True)
        start = next((i + 1 for i, o in enumerate(items) if o["id"] == after), 0)
        page = items[start : start + limit]
        return page, (page[-1]["id"] if start + limit < len(items) else None)

    def get(self, opp_id: str, user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        item = self._items.get(opp_id)
        return {**item, "user_id": user_id or item.get("user_id")} if item else None

    def load_state(self, opp_id: str, user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        return self._states.get(opp_id)

    def find_by_key(self, user_id: str, key: str) -> Optional[Dict[str, Any]]:
        return None

    def set_status(self, *args, **kwargs):
        raise ops.TransitionError("Harness: jobs are read-only")

    approve = set_status

    def set_fit_score(self, *args, **kwargs):
        raise ops.TransitionError("Harness: jobs are read-only")

    def capture(self, *args, **kwargs):
        raise ValueError("Harness: jobs are read-only")

    attach_capture = capture


def get_store() -> ops.OpportunityStore:
    """Process-wide store; tests override this dependency. The UI harness gets fixture jobs."""
    global _store, _harness_store
    if is_harness_mode():
        if _harness_store is None:
            _harness_store = HarnessOpportunityStore(get_fixtures_dir() / "opportunities" / "opportunities.json")
        return _harness_store  # type: ignore[return-value]
    if _store is None:
        _store = ops.OpportunityStore()
    return _store


def _user_id(session: Session) -> str:
    user = session.get("user") or {}
    uid = user.get("id") if isinstance(user, dict) else None
    if not uid:
        raise HTTPException(status_code=401, detail="Authentication required")
    return str(uid)


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value


def serialize(opp: Dict[str, Any], *, full: bool = False) -> Dict[str, Any]:
    """An opportunity for the browser. Lists omit the captured text and HTML (``has_capture``
    says whether there is one); ``full`` includes the text, never the HTML or the lease."""
    out = {k: v for k, v in opp.items() if k not in ("capture", "lease")}
    capture = opp.get("capture") or {}
    out["has_capture"] = bool(str(capture.get("text") or "").strip())
    out["capture_via"] = capture.get("via") or ""
    out["captured_at"] = capture.get("captured_at")
    if full:
        out["capture_text"] = capture.get("text") or ""
    return _jsonable(out)


def _input_needed_for(store: ops.OpportunityStore, opp: Dict[str, Any], user_id: str) -> List[Dict[str, Any]]:
    """The job's open questions (``input_needed``). The batch stores them on the job when it
    finishes drafting; jobs finished before that only carry the count, so fall back to the
    drafts' state. Never raises: a job without readable drafts just lists no questions."""
    if "input_needed" in opp:
        return opp.get("input_needed") or []
    if not opp.get("input_needed_count"):
        return []
    try:
        state = store.load_state(str(opp.get("id")), user_id)
    except Exception:
        logger.warning("could not load the drafts of %s for its open questions", opp.get("id"), exc_info=True)
        return []
    return ops.input_needed_items((state or {}).get("vendors") or {})


def _serialize_with_questions(store: ops.OpportunityStore, opp: Dict[str, Any], user_id: str, *, full: bool = False) -> Dict[str, Any]:
    out = serialize(opp, full=full)
    if out.get("input_needed_count") or "input_needed" in out:
        out["input_needed"] = _input_needed_for(store, opp, user_id)
    return out


def _transition(store: ops.OpportunityStore, opp_id: str, user_id: str, to_state: str, from_states: List[str], fields=None):
    try:
        return store.set_status(opp_id, to_state, from_states=from_states, user_id=user_id, fields=fields)
    except KeyError:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    except ops.OwnershipError:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    except ops.TransitionError as e:
        raise HTTPException(status_code=409, detail=str(e))


class ApproveRequest(BaseModel):
    # What the drafts start with and follow (batch.guidance_note); both optional.
    incipit: Optional[str] = ""
    outline: Optional[str] = ""


class SkipRequest(BaseModel):
    reason: Optional[str] = ""


class ManualRequest(BaseModel):
    url: Optional[str] = ""
    title: Optional[str] = ""
    company: Optional[str] = ""
    text: Optional[str] = ""
    vendors: Optional[List[str]] = None


class CaptureRequest(BaseModel):
    text: Optional[str] = ""
    html: Optional[str] = ""
    url: Optional[str] = ""


class DoneRequest(BaseModel):
    document_id: Optional[str] = ""
    # Approve without queuing: the job needs no cover letter, so it skips drafting.
    no_letter: bool = False


class RateRequest(BaseModel):
    """The user's fit estimate for a job; null clears the override (the computed score shows)."""

    score: Optional[float] = None


class ReenableRequest(BaseModel):
    """Re-enable an archived job; ``score`` optionally changes its fit estimate at once."""

    score: Optional[float] = None


MAX_PAGE_SIZE = 50


@router.get("/")
def list_opportunities(
    status: Optional[str] = None,
    limit: Optional[int] = None,
    after: Optional[str] = None,
    session: Session = Depends(get_session),
    store: ops.OpportunityStore = Depends(get_store),
):
    """With ``limit``: one page of the jobs in ``status`` (required), newest first; ``next`` is the
    ``after`` of the following page. Without it: every matching job (each one a Firestore read)."""
    statuses = [s.strip() for s in (status or "").split(",") if s.strip()] or None
    uid = _user_id(session)
    next_after = None
    if limit is not None:
        if not statuses:
            raise HTTPException(status_code=400, detail="status is required with limit")
        items, next_after = store.page_for_user(uid, statuses, max(1, min(limit, MAX_PAGE_SIZE)), after)
    else:
        items = store.list_for_user(uid, statuses)
    in_progress = work_slots.opportunities_in_progress(session)
    return {
        "status": "ok",
        "opportunities": [{**_serialize_with_questions(store, o, uid), "in_progress": o.get("id") in in_progress} for o in items],
        "next": next_after,
    }


@router.get("/counts/")
def count_opportunities(session: Session = Depends(get_session), store: ops.OpportunityStore = Depends(get_store)):
    """Jobs per status (count aggregations, not one read per job) and the jobs with a letter in progress."""
    uid = _user_id(session)
    in_progress = []
    for opp_id in sorted(work_slots.opportunities_in_progress(session)):
        try:
            opp = store.get(opp_id, uid)
        except ops.OwnershipError:
            continue
        if opp:
            in_progress.append({**serialize(opp), "in_progress": True})
    return {"status": "ok", "counts": store.count_by_status(uid), "in_progress": in_progress}


@router.get("/{opp_id}/")
def get_opportunity(opp_id: str, session: Session = Depends(get_session), store: ops.OpportunityStore = Depends(get_store)):
    try:
        opp = store.get(opp_id, _user_id(session))
    except ops.OwnershipError:
        opp = None
    if not opp:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    return {"status": "ok", "opportunity": _serialize_with_questions(store, opp, _user_id(session), full=True)}


@router.post("/{opp_id}/approve/")
def approve(opp_id: str, data: ApproveRequest = ApproveRequest(), session: Session = Depends(get_session), store: ops.OpportunityStore = Depends(get_store)):
    """``captured`` (queued) when the job already has its posting text, else ``approved``."""
    try:
        opp, message = store.approve(opp_id, user_id=_user_id(session), guidance=ops.guidance_fields(data.incipit, data.outline))
    except (KeyError, ops.OwnershipError):
        raise HTTPException(status_code=404, detail="Opportunity not found")
    except ops.TransitionError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"status": "ok", "opportunity": serialize(opp), "message": message}


@router.post("/{opp_id}/skip/")
def skip(opp_id: str, data: SkipRequest, session: Session = Depends(get_session), store: ops.OpportunityStore = Depends(get_store)):
    reason = (data.reason or "").strip()[:500]
    opp = _transition(
        store,
        opp_id,
        _user_id(session),
        ops.SKIPPED,
        [ops.PROPOSED, ops.APPROVED, ops.CAPTURED, ops.RATED, ops.ARCHIVED, ops.FAILED, ops.READY],
        {"skip_reason": reason or None},
    )
    return {"status": "ok", "opportunity": serialize(opp)}


@router.post("/{opp_id}/unskip/")
def unskip(opp_id: str, session: Session = Depends(get_session), store: ops.OpportunityStore = Depends(get_store)):
    opp = _transition(store, opp_id, _user_id(session), ops.PROPOSED, [ops.SKIPPED], {"skip_reason": None})
    return {"status": "ok", "opportunity": serialize(opp)}


@router.post("/{opp_id}/retry/")
def retry(opp_id: str, session: Session = Depends(get_session), store: ops.OpportunityStore = Depends(get_store)):
    opp = _transition(store, opp_id, _user_id(session), ops.CAPTURED, [ops.FAILED, ops.READY], {"vendors_failed": {}, "vendors_pending": []})
    return {"status": "ok", "opportunity": serialize(opp)}


@router.post("/{opp_id}/rate/")
def set_fit(opp_id: str, data: RateRequest, session: Session = Depends(get_session), store: ops.OpportunityStore = Depends(get_store)):
    """The user's fit estimate for a job (shown next to the desktop's computed rating; it decides
    which rated jobs are drafted first). Works on any open job, rated or not yet."""
    try:
        opp = store.set_fit_score(opp_id, fit_scores.normalize_score(data.score), user_id=_user_id(session))
    except KeyError:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    except ops.OwnershipError:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    except ops.TransitionError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"status": "ok", "opportunity": serialize(opp)}


@router.post("/{opp_id}/reenable/")
def reenable(opp_id: str, data: ReenableRequest, session: Session = Depends(get_session), store: ops.OpportunityStore = Depends(get_store)):
    """An archived job comes back to the rated queue with a fresh archive window; ``score``
    optionally changes its fit estimate in the same call."""
    fields: Dict[str, Any] = {"archived_at": None, "archive_reason": None, "fit_rated_at": datetime.now(timezone.utc)}
    score = fit_scores.normalize_score(data.score)
    if score is not None:
        fields["fit_score_user"] = score
    opp = _transition(store, opp_id, _user_id(session), ops.RATED, [ops.ARCHIVED], fields)
    return {"status": "ok", "opportunity": serialize(opp)}


@router.post("/manual/")
def add_manual(data: ManualRequest, session: Session = Depends(get_session), store: ops.OpportunityStore = Depends(get_store)):
    try:
        opp_id, status, message = store.capture(
            _user_id(session),
            url=data.url or "",
            text=data.text or "",
            via="manual",
            title=data.title or "",
            company=data.company or "",
            vendors_requested=data.vendors,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "ok", "id": opp_id, "opportunity_status": status, "message": message}


@router.post("/{opp_id}/capture/")
def attach_capture(opp_id: str, data: CaptureRequest, session: Session = Depends(get_session), store: ops.OpportunityStore = Depends(get_store)):
    try:
        status, message = store.attach_capture(opp_id, _user_id(session), text=data.text or "", via="share_text", html=data.html or None)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except (KeyError, ops.OwnershipError):
        raise HTTPException(status_code=404, detail="Opportunity not found")
    return {"status": "ok", "id": opp_id, "opportunity_status": status, "message": message}


class OpenRequest(BaseModel):
    """``reload`` drops the work done on this job here and loads the desktop's drafts again."""

    reload: bool = False


def _response_state(session: Session) -> Dict[str, Any]:
    return {k: v for k, v in session.items() if k not in ("cv_text", "user", "auth_time", work_slots.SLOTS_KEY)}


@router.post("/{opp_id}/open/")
def open_opportunity(
    opp_id: str,
    request: Request,
    data: Optional[OpenRequest] = None,
    session: Session = Depends(get_session),
    store: ops.OpportunityStore = Depends(get_store),
):
    """Make this job's letter the cookie session and return it, without ``cv_text``.

    Each job has its own slot (``work_slots``): the work in progress (a new letter or another job)
    is parked, and the job's own earlier work comes back. The first time, or with ``reload``, the
    desktop's drafts are loaded into a fresh session, like a backup restore.
    """
    set_current_request(request)
    reload = bool(data and data.reload)
    user_id = _user_id(session)
    try:
        opp = store.get(opp_id, user_id)
    except ops.OwnershipError:
        opp = None
    if not opp:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    state = store.load_state(opp_id, user_id)
    if not state:
        raise HTTPException(status_code=409, detail=f"No drafts yet: this job is '{opp.get('status')}'.")
    log_user_input_event("opportunities.open", {"opportunity_id": opp_id, "reload": reload})
    target = work_slots.batch_slot(opp_id)
    if work_slots.current_slot(session) == target and not reload:
        resumed = True
    else:
        resumed = work_slots.switch_slot(session, target, resume=not reload)
    if resumed:
        return {
            "status": "ok",
            "session_id": session.session_key,
            "opportunity": serialize(opp),
            "session_state": _response_state(session),
            "resumed": True,
        }
    envelope = {"user_id": opp.get("user_id"), "session": {k: v for k, v in state.items() if k != "cv_text"}}
    try:
        session_state = apply_backup_to_session_dict(session, envelope, user_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not session.get("cv_text"):
        cv = latest_cv_text(get_user_data(user_id, use_cache=True) or {})
        if cv:
            session["cv_text"] = cv
    session[SESSION_OPPORTUNITY_KEY] = opp_id
    # Mark restored keys dirty so the session middleware persists them.
    for key in list(session_state.keys()):
        if key in session:
            session[key] = session[key]
    response_state = {k: v for k, v in session_state.items() if k != "cv_text"}
    return {
        "status": "ok",
        "session_id": session.session_key,
        "opportunity": serialize(opp),
        "session_state": response_state,
        "resumed": False,
    }


@router.post("/{opp_id}/done/")
def mark_done(opp_id: str, data: DoneRequest, session: Session = Depends(get_session), store: ops.OpportunityStore = Depends(get_store)):
    from_states = [s for s in ops.STATUSES if s not in (ops.DRAFTING, ops.DONE, ops.APPLIED)]
    fields = {"document_id": (data.document_id or "").strip() or None, "no_letter": data.no_letter, "skip_reason": None}
    opp = _transition(store, opp_id, _user_id(session), ops.DONE, from_states, fields)
    if session.get(SESSION_OPPORTUNITY_KEY) == opp_id:
        session.pop(SESSION_OPPORTUNITY_KEY, None)
    message = "Approved without a letter: it is under Applied." if data.no_letter else None
    return {"status": "ok", "opportunity": serialize(opp), "message": message}


def finish_session_opportunity(session: Session, user_id: str, document_id: str) -> Dict[str, Any]:
    """After a letter is saved: when it came from an opened opportunity, link the document and
    mark the job done. Returns fields to merge into the save response (never raises)."""
    opp_id = session.get(SESSION_OPPORTUNITY_KEY)
    if not opp_id or not document_id:
        return {}
    from_states = [s for s in ops.STATUSES if s not in (ops.DRAFTING, ops.DONE, ops.APPLIED)]
    try:
        get_store().set_status(str(opp_id), ops.DONE, from_states=from_states, user_id=user_id, fields={"document_id": document_id})
    except ops.TransitionError:
        # Already done (an earlier save) or applied: nothing to report.
        session.pop(SESSION_OPPORTUNITY_KEY, None)
        return {"opportunity_id": opp_id}
    except Exception as exc:
        logger.warning("could not mark opportunity %s done: %s", opp_id, exc)
        return {"opportunity_warning": f"Letter saved, but the job could not be marked done: {exc}"}
    session.pop(SESSION_OPPORTUNITY_KEY, None)
    return {"opportunity_id": opp_id}
