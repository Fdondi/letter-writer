"""Server guards: spending limits, the one-poller lock, re-login after 24 hours, the capture stash sweep."""
import os
import time

import pytest
from fastapi import HTTPException

from letter_writer_server.api import cost_utils
from letter_writer_server.core import job_capture_stash, session as sess


def test_spending_limit_blocks_at_monthly_limit(monkeypatch):
    monkeypatch.setattr(cost_utils, "_get_user_monthly_cost_with_pending", lambda uid, s, months_back=1: (cost_utils.MONTHLY_LIMIT_USD, None))
    status, reason = cost_utils.spending_limit_error("u1")
    assert status == 402 and "Monthly" in reason


def test_spending_limit_fails_closed_when_costs_unreadable(monkeypatch):
    monkeypatch.setattr(cost_utils, "_get_user_monthly_cost_with_pending", lambda uid, s, months_back=1: (0.0, "bigquery down"))
    assert cost_utils.spending_limit_error("u1")[0] == 503


def test_only_one_poller_gets_the_agentic_lock(monkeypatch, tmp_path):
    monkeypatch.setattr(sess, "SESSION_STORAGE_DIR", tmp_path)
    assert sess.try_acquire_agentic_lock("s1") is True
    assert sess.try_acquire_agentic_lock("s1") is False
    sess.release_agentic_lock("s1")
    assert sess.try_acquire_agentic_lock("s1") is True


def test_stale_agentic_lock_is_taken_over(monkeypatch, tmp_path):
    monkeypatch.setattr(sess, "SESSION_STORAGE_DIR", tmp_path)
    assert sess.try_acquire_agentic_lock("s1")
    old = time.time() - 1000
    os.utime(sess.agentic_processing_lock_path("s1"), (old, old))
    assert sess.try_acquire_agentic_lock("s1", timeout_seconds=120.0) is True


def test_require_auth_rejects_a_login_older_than_24_hours():
    session = sess.Session({"user": {"id": "u1"}, "auth_time": time.time() - sess.AUTH_MAX_AGE_SECONDS - 5})
    with pytest.raises(HTTPException) as exc:
        sess.require_auth(session)
    assert exc.value.status_code == 401
    assert "user" not in session


def test_require_auth_accepts_a_fresh_login():
    session = sess.Session({"user": {"id": "u1"}, "auth_time": time.time()})
    assert sess.require_auth(session) == {"id": "u1"}


def test_stash_sweeps_captures_nobody_opened(monkeypatch, tmp_path):
    monkeypatch.setattr(job_capture_stash, "_STASH_DIR", tmp_path)
    stale = job_capture_stash.store_capture({"url": "", "title": "", "text": "old", "html": ""})
    path = tmp_path / f"{stale}.json"
    old = time.time() - job_capture_stash.CAPTURE_TTL_SECONDS - 60
    os.utime(path, (old, old))
    job_capture_stash.store_capture({"url": "", "title": "", "text": "new", "html": ""})
    assert not path.exists()
