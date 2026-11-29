"""CursorClient with a stubbed CLI: no test here starts the real ``cursor-agent``."""
import json
import os

import pytest

from letter_writer.client import get_client
from letter_writer.clients import cursor
from letter_writer.clients.base import ModelRole, ModelVendor
from letter_writer.clients.cursor import CursorClient, CursorError


class Recorder:
    def __init__(self, result="hello", code=0):
        self.calls, self.result, self.code = [], result, code

    def __call__(self, argv, stdin_text, timeout_s, cwd, env):
        cli_json = os.path.join(cwd, ".cursor", "cli.json")
        lockdown = json.load(open(cli_json, encoding="utf-8")) if os.path.exists(cli_json) else None
        self.calls.append({"argv": argv, "stdin": stdin_text, "env": env, "cwd": cwd, "lockdown": lockdown})
        return self.code, json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": self.result}), ""


@pytest.fixture(autouse=True)
def fake_binary(monkeypatch):
    monkeypatch.setattr(cursor, "cursor_binary", lambda: "/opt/fake/cursor-agent")


def test_get_client_returns_cursor_client():
    assert isinstance(get_client(ModelVendor.CURSOR), CursorClient)


def test_prompt_on_stdin_with_the_system_prompt_first_and_no_force():
    rec = Recorder()
    out = CursorClient(runner=rec).call(ModelRole.LETTER_DRAFT, "SYSTEM", ["first", "second"], system_cache_prefix="DOCS")
    assert out == "hello"
    call = rec.calls[0]
    assert call["argv"][:6] == ["/opt/fake/cursor-agent", "-p", "--output-format", "json", "--model", "grok-4.7-medium"]
    assert "--force" not in call["argv"] and "--yolo" not in call["argv"] and "--approve-mcps" not in call["argv"]
    assert call["argv"][call["argv"].index("--mode") + 1] == "ask"
    assert call["argv"][call["argv"].index("--workspace") + 1] == call["cwd"]  # --trust covers only the empty temp dir
    # Deny beats any allow in ~/.cursor/cli-config.json: no shell, files, web or MCP even under prompt injection.
    assert set(call["lockdown"]["permissions"]["deny"]) == {"Shell(*)", "Read(**)", "Write(**)", "WebFetch(*)", "Mcp(*:*)"}
    assert call["lockdown"]["permissions"]["allow"] == []
    # The cached documents merge into the system prompt (before it, as for every vendor).
    assert call["stdin"].startswith("<instructions>\nDOCS\n\nSYSTEM\n</instructions>")
    assert call["stdin"].index("</instructions>") < call["stdin"].index("first") < call["stdin"].index("second")
    assert not any(k.startswith("CLAUDE_CODE_") for k in call["env"])


def test_an_exhausted_model_falls_back_to_its_configured_older_grok():
    models = []

    def runner(argv, stdin_text, timeout_s, cwd, env):
        models.append(argv[argv.index("--model") + 1])
        if len(models) == 1:
            return 1, "", "Retry attempt 3...\nRetriableError: [resource_exhausted] Error\n"
        return 0, json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "from 4.6"}), ""

    assert CursorClient(runner=runner).call(ModelRole.LETTER_DRAFT, "s", ["u"]) == "from 4.6"
    assert models == ["grok-4.7-medium", "cursor-grok-4.6-medium"]


def test_an_unavailable_server_gets_one_more_try(monkeypatch):
    monkeypatch.setattr(cursor, "UNAVAILABLE_RETRY_S", 0)
    calls = []

    def runner(argv, stdin_text, timeout_s, cwd, env):
        calls.append(1)
        if len(calls) == 1:
            return 1, "", "Error: [unavailable]\n"
        return 0, json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "second try"}), ""

    assert CursorClient(runner=runner).call(ModelRole.LETTER_DRAFT, "s", ["u"]) == "second try"
    assert len(calls) == 2


def test_a_schema_becomes_an_instruction_and_the_json_is_cut_out():
    rec = Recorder(result='Here you go:\n```json\n{"draft_letter": "Dear FAKE"}\n```')
    fmt = {"type": "json_schema", "json_schema": {"schema": {"type": "object", "properties": {"draft_letter": {"type": "string"}}}}}
    out = CursorClient(runner=rec).call(ModelRole.LETTER_DRAFT, "S", ["u"], response_format=fmt)
    assert json.loads(out) == {"draft_letter": "Dear FAKE"}
    assert '"draft_letter"' in rec.calls[0]["stdin"] and "JSON Schema" in rec.calls[0]["stdin"]
    with pytest.raises(CursorError, match="no JSON object"):
        CursorClient(runner=Recorder(result="no json here")).call(ModelRole.FEEDBACK, "S", ["u"], response_format=fmt)


def test_missing_cli_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(cursor, "cursor_binary", lambda: None)
    with pytest.raises(CursorError, match="not installed"):
        CursorClient(runner=Recorder()).call(ModelRole.FEEDBACK, "S", ["u"])
