"""GET /api/vendors/: a vendor we have through a harness CLI is never also listed through its API."""
import time

from letter_writer_server.api import misc
from letter_writer_server.core.session import Session


def _session(selected=None):
    # No "user" unless a saved selection is given: with a user and no selection the endpoint
    # reads personal-data from Firestore, which these tests do not need.
    data = {"auth_time": time.time()}
    if selected is not None:
        data["user"] = {"id": "u1", "email": "me@example.invalid"}
        data["metadata"] = {"common": {"selected_vendors": selected}}
    return Session(data, session_key="test-session")


def test_harness_installed_hides_the_api_vendor(monkeypatch):
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    monkeypatch.setattr("letter_writer.clients.cursor.cursor_binary", lambda: "/usr/bin/cursor-agent")
    res = misc.list_vendors(session=_session(["openai"]))
    listed = res["active"] + res["inactive"]
    assert "claude_code" in listed and "cursor" in listed
    # Grok runs through Cursor, Anthropic through Claude Code: no API entries next to them.
    assert "grok" not in listed and "anthropic" not in listed


def test_without_clis_the_apis_stay_and_harnesses_drop(monkeypatch):
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: None)
    monkeypatch.setattr("letter_writer.clients.cursor.cursor_binary", lambda: None)
    res = misc.list_vendors(session=_session(["openai"]))
    listed = res["active"] + res["inactive"]
    assert "grok" in listed and "anthropic" in listed
    assert "cursor" not in listed and "claude_code" not in listed


def test_stale_saved_selection_cannot_resurrect_the_api_vendor(monkeypatch):
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: None)
    monkeypatch.setattr("letter_writer.clients.cursor.cursor_binary", lambda: "/usr/bin/cursor-agent")
    res = misc.list_vendors(session=_session(["grok", "cursor", "mistral"]))
    listed = res["active"] + res["inactive"]
    assert "grok" not in listed
    assert "cursor" in res["active"] and "mistral" in res["active"]
