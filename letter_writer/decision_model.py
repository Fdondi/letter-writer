"""TypeSafe System One decision model (Jev), called as the phone's ``DecisionModelClient`` does.

``POST {DECISION_MODEL_BASE_URL}/v1/systemone`` with ``{model, state, questions}``. Answers come
back per question id: ``score`` (expected criterion index 0..n-1, plus ``confidence``) for score
questions, ``noul`` (probability of yes) for noul questions. The key is ``TYPESAFE_KEY`` in .env
(the phone keeps the same key as "Decision model (Jev)"). An Ollaya server speaks the same format.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Optional

import httpx

DEFAULT_BASE_URL = "https://api.typesafe.ai"
DEFAULT_MODEL = "jev-1.13.0"
PRICE_PER_MTOK_INPUT = 0.042  # TypeSafe list price, input tokens only (as in the app)


class DecisionModelUnavailable(RuntimeError):
    """The decision model could not answer; the message is safe to show."""


def decide(state: str, questions: Dict[str, Any], *, http: Optional[httpx.Client] = None) -> Dict[str, Any]:
    """One System One call. Returns the response (``model``, ``answers``, ``usage``)."""
    key = (os.environ.get("TYPESAFE_KEY") or "").strip()
    if not key:
        raise DecisionModelUnavailable("TYPESAFE_KEY is not set; add the phone's TypeSafe key to .env.")
    base = (os.environ.get("DECISION_MODEL_BASE_URL") or DEFAULT_BASE_URL).strip().rstrip("/")
    body = {"model": os.environ.get("DECISION_MODEL") or DEFAULT_MODEL, "state": state, "questions": questions}
    client = http or httpx.Client(timeout=httpx.Timeout(120.0, connect=10.0))
    try:
        resp = client.post(f"{base}/v1/systemone", json=body, headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        raise DecisionModelUnavailable(f"Decision model request to {base} failed: {type(exc).__name__}: {exc}") from exc
    finally:
        if http is None:
            client.close()
    if resp.status_code >= 400:
        raise DecisionModelUnavailable(f"Decision model returned HTTP {resp.status_code}: {resp.text[:300]}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise DecisionModelUnavailable(f"Decision model returned non-JSON: {resp.text[:300]}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("answers"), dict):
        raise DecisionModelUnavailable(f"Decision model response has no answers: {str(data)[:300]}")
    return data
