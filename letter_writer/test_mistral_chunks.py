"""Unit tests for Mistral response chunk extraction (no live API calls).

Reasoning models return ``message.content`` as a list of chunks in which
``ThinkChunk`` carries the model's reasoning. That reasoning must never reach
the user, and the ``TextChunk`` parts must be joined into plain text — not
``str()``-ed into a repr like "[ThinkChunk(thinking=[TextChunk(text='...')])]".
"""

import importlib
from types import SimpleNamespace

import pytest

# mistralai 3.x ships models under mistralai.client.models; older layouts use mistralai.models.
models = None
for _mod in ("mistralai.client.models", "mistralai.models"):
    try:
        models = importlib.import_module(_mod)
        break
    except ImportError:
        continue
if models is None:
    pytest.skip("mistralai models module not available", allow_module_level=True)

from letter_writer.clients.mistral import MistralClient


def _client(monkeypatch) -> MistralClient:
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    return MistralClient()


def test_extract_text_skips_think_chunks(monkeypatch):
    client = _client(monkeypatch)
    content = [
        models.ThinkChunk(thinking=[models.TextChunk(text="internal reasoning")]),
        models.TextChunk(text='{"draft_letter": "Bonjour"}'),
        models.TextChunk(text=" suite"),
    ]
    out = client._extract_text_from_chunks(content)
    assert out == '{"draft_letter": "Bonjour"} suite'
    assert "internal reasoning" not in out
    assert "ThinkChunk" not in out


def test_extract_text_passthrough_string_and_dict_chunks(monkeypatch):
    client = _client(monkeypatch)
    assert client._extract_text_from_chunks("plain text") == "plain text"
    out = client._extract_text_from_chunks(
        [
            {"type": "thinking", "thinking": [{"type": "text", "text": "hidden"}]},
            {"type": "text", "text": "visible"},
        ]
    )
    assert out == "visible"


def test_chat_complete_parses_chunk_list_content(monkeypatch):
    """chat.complete content as a chunk list must come back as plain text."""
    client = _client(monkeypatch)
    captured = {}

    def fake_complete(**kwargs):
        captured.update(kwargs)
        message = SimpleNamespace(
            content=[
                models.ThinkChunk(thinking=[models.TextChunk(text="reasoning...")]),
                models.TextChunk(text='{"draft_letter": "Bonjour"}'),
            ]
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        )

    fake_sdk = SimpleNamespace(chat=SimpleNamespace(complete=fake_complete))
    monkeypatch.setattr(client, "_mistral", lambda: fake_sdk)
    out = client._chat_complete(
        "magistral-medium", "sys", ["hi"], response_format={"type": "json_object"}
    )
    assert out == '{"draft_letter": "Bonjour"}'
    assert captured["response_format"] == {"type": "json_object"}


def test_chat_complete_string_content_unchanged(monkeypatch):
    client = _client(monkeypatch)

    def fake_complete(**kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="  plan text  "))],
            usage=None,
        )

    fake_sdk = SimpleNamespace(chat=SimpleNamespace(complete=fake_complete))
    monkeypatch.setattr(client, "_mistral", lambda: fake_sdk)
    assert client._chat_complete("mistral-small", "sys", ["hi"]) == "plan text"
