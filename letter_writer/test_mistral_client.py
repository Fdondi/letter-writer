"""MistralClient with a stubbed SDK: reasoning models answer with [ThinkChunk, TextChunk]."""
from types import SimpleNamespace

from mistralai.client.models import TextChunk, ThinkChunk

from letter_writer.clients.base import ModelRole
from letter_writer.clients.mistral import MistralClient


def test_chat_answer_drops_thinking_chunks(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    client = MistralClient()
    content = [ThinkChunk(thinking=[TextChunk(text="The user wants a letter...")]), TextChunk(text="Dear team,")]
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )
    sdk = SimpleNamespace(chat=SimpleNamespace(complete=lambda **_: response))
    monkeypatch.setattr(client, "_mistral", lambda: sdk)
    assert client.call(ModelRole.LETTER_DRAFT, "system", ["user"]) == "Dear team,"
