"""Live and batch work kept apart in the cookie session.

The app has two routes: writing a new letter by hand ("live") and finishing the letters the desktop
pipeline drafted ("batch", one slot per job). Each slot is its own server session file. Switching
parks the current session under its slot name and moves the cookie onto the target slot's session,
or onto a fresh one, so nothing is replaced and nobody has to be asked.

The slot map (slot name -> parked session key) travels with the active session; parked files keep
their data untouched until the user comes back to them.
"""
from __future__ import annotations

import secrets
from typing import Any, Dict, Optional

from letter_writer_server.core.session import load_session_from_storage, save_session_to_storage
from letter_writer_server.core.session_backup import has_reconstructable_work, summarize_session_backup

LIVE = "live"
BATCH = "batch"
MODES = (LIVE, BATCH)

SLOTS_KEY = "work_slots"
SLOT_KEY = "work_slot"
# The job whose drafts this session holds; saving the letter marks that job done.
OPPORTUNITY_KEY = "opportunity_id"

# Kept on the new session when switching or clearing: the sign-in and the slot bookkeeping.
CARRIED_KEYS = ("user", "auth_time")

# Parked slots beyond this are forgotten, oldest first (their files expire on their own).
MAX_PARKED = 30


def batch_slot(opportunity_id: str) -> str:
    return f"{BATCH}:{opportunity_id}"


def mode_of(slot: Optional[str]) -> str:
    return BATCH if str(slot or "").split(":", 1)[0] == BATCH else LIVE


def current_slot(session: Dict[str, Any]) -> str:
    slot = session.get(SLOT_KEY)
    if slot:
        return str(slot)
    opp = session.get(OPPORTUNITY_KEY)
    return batch_slot(str(opp)) if opp else LIVE


def parked_slots(session: Dict[str, Any]) -> Dict[str, str]:
    slots = session.get(SLOTS_KEY)
    return {str(k): str(v) for k, v in slots.items() if v} if isinstance(slots, dict) else {}


def carried_state(session: Dict[str, Any]) -> Dict[str, Any]:
    """What a fresh session inherits on /clear/: the sign-in and the slot bookkeeping."""
    out = {k: session.get(k) for k in CARRIED_KEYS if session.get(k) is not None}
    if SLOTS_KEY in session:
        out[SLOTS_KEY] = session.get(SLOTS_KEY)
    out[SLOT_KEY] = current_slot(session)
    return out


def _owner(data: Dict[str, Any]) -> Optional[str]:
    user = data.get("user")
    if isinstance(user, dict) and user.get("id") is not None:
        return str(user["id"])
    return None


def switch_slot(session, target: str, *, resume: bool = True) -> bool:
    """Park the current session and make ``target`` the active slot.

    ``session`` is the request's cookie session (its ``session_key`` is what the cookie is set to).
    Returns True when ``target``'s parked work was resumed, False when it starts empty
    (never parked, expired, another user's, or ``resume=False``).
    """
    current = current_slot(session)
    slots = parked_slots(session)
    old_key = session.session_key
    data = dict(session)
    if old_key and current != target and has_reconstructable_work(data):
        data[SLOT_KEY] = current
        # The middleware only writes the active key, so the parked file is written here.
        save_session_to_storage(old_key, data)
        slots.pop(current, None)
        slots[current] = old_key
    else:
        slots.pop(current, None)

    target_key = slots.pop(target, None)
    restored: Dict[str, Any] = {}
    if resume and target_key and target_key != old_key:
        restored = load_session_from_storage(target_key) or {}
    resumed = bool(restored) and _owner(restored) == _owner(data) and has_reconstructable_work(restored)

    while len(slots) > MAX_PARKED:
        slots.pop(next(iter(slots)))

    carry = {k: data[k] for k in CARRIED_KEYS if data.get(k) is not None}
    session.clear()
    if resumed:
        session.update({k: v for k, v in restored.items() if not str(k).startswith("_") and k not in (SLOTS_KEY,)})
        session.session_key = target_key
    else:
        session.session_key = secrets.token_urlsafe(32)
        # The CV snapshot generation uses; /init/ and /open/ refresh it from the profile.
        if data.get("cv_text"):
            session["cv_text"] = data["cv_text"]
    session.update(carry)
    session[SLOTS_KEY] = slots
    session[SLOT_KEY] = target
    return resumed


def live_summary(session: Dict[str, Any]) -> Dict[str, Any]:
    """Company/title of the live letter in progress (active or parked), for the home page."""
    if mode_of(current_slot(session)) == LIVE:
        data = dict(session)
    else:
        key = parked_slots(session).get(LIVE)
        data = load_session_from_storage(key) if key else {}
        if data and _owner(data) != _owner(dict(session)):
            data = {}
    if not data or not has_reconstructable_work(data):
        return {"in_progress": False}
    summary = summarize_session_backup(data)
    return {
        "in_progress": True,
        "company_name": summary.get("company_name") or "",
        "job_title": summary.get("job_title") or "",
        "stage": summary.get("stage") or "",
    }


def opportunities_in_progress(session: Dict[str, Any]) -> set:
    """Job ids with a letter in progress on this account (the active slot or a parked one)."""
    slots = set(parked_slots(session)) | {current_slot(session)}
    return {s.split(":", 1)[1] for s in slots if mode_of(s) == BATCH and ":" in s}
