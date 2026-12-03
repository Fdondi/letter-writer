"""Structured paragraph tagging: stage normalization, company/competence lists, output parsers."""

import pytest

from letter_writer.letter_generation import (
    _tagging_block,
    parse_draft_letter_paragraphs_output,
    parse_paragraph_continue_output,
    parse_paragraph_regenerate_output,
)
from letter_writer.letter_tagging import (
    KNOWN_COMPANY_NAMES,
    LETTER_STAGES,
    normalize_company_list,
    normalize_paragraph_entries,
    normalize_paragraph_entry,
    normalize_stage,
    normalize_string_list,
    stage_index,
)


def test_normalize_stage_canonical_and_aliases():
    assert normalize_stage("INTRO") == "INTRO"
    assert normalize_stage("you are great") == "YOU_ARE_GREAT"
    assert normalize_stage("YOU_ARE_GREAT") == "YOU_ARE_GREAT"
    assert normalize_stage("We Are Great Together") == "WE_ARE_GREAT_TOGETHER"
    assert normalize_stage("call-to-action") == "CALL_TO_ACTION"
    assert normalize_stage("Outro") == "OUTRO"
    assert normalize_stage("  ") is None
    assert normalize_stage("nonsense") is None
    assert stage_index("INTRO") == 0 and stage_index("OUTRO") == len(LETTER_STAGES) - 1
    assert stage_index(None) == len(LETTER_STAGES) and stage_index("bogus") == len(LETTER_STAGES)


def test_normalize_lists_dedup_and_snap_company_spelling():
    assert normalize_string_list([" Python ", "python", "", "Git"]) == ["Python", "Git"]
    assert normalize_company_list(["google", "GOOGLE", "Randstad ", "Acme"]) == ["Google", "Randstad", "Acme"]
    assert KNOWN_COMPANY_NAMES == (
        "Randstad", "Hoshii", "DeepImpact", "DoubleCloud", "Firebolt", "F-Trust", "Google", "Ascent", "Rulex",
    )
    assert normalize_string_list(None) == [] and normalize_company_list("x") == []


def test_normalize_paragraph_entry_shapes():
    assert normalize_paragraph_entry("  just text  ") == {
        "stage": None, "text": "just text", "companies": [], "competences": [],
    }
    assert normalize_paragraph_entry({"text": "Hi", "stage": "intro", "companies": ["google"], "competences": ["Python", "python"]}) == {
        "stage": "INTRO", "text": "Hi", "companies": ["Google"], "competences": ["Python"],
    }
    assert normalize_paragraph_entry({"stage": "OUTRO"}) is None
    assert normalize_paragraph_entries({"paragraphs": [{"text": "A"}, {"text": ""}]})[0]["text"] == "A"
    assert normalize_paragraph_entries([{"paragraph": "B", "stage": "closing"}]) == [
        {"stage": "OUTRO", "text": "B", "companies": [], "competences": []}
    ]
    assert normalize_paragraph_entries(None) == []


def test_parse_draft_letter_paragraphs_output_structured_and_legacy():
    structured = {
        "paragraphs": [
            {"stage": "INTRO", "text": "Dear Acme,", "companies": [], "competences": []},
            {"stage": "I am great", "text": "At Google I ...", "companies": ["google"], "competences": ["Python"]},
        ],
        "known_weaknesses": [{"requirement": "CISSP", "gap": "not certified"}],
    }
    paragraphs, weaknesses = parse_draft_letter_paragraphs_output(structured)
    assert [p["stage"] for p in paragraphs] == ["INTRO", "I_AM_GREAT"]
    assert paragraphs[1]["companies"] == ["Google"] and paragraphs[1]["competences"] == ["Python"]
    assert weaknesses == [{"id": weaknesses[0]["id"], "requirement": "CISSP", "gap": "not certified"}]

    # Legacy {"draft_letter": ...} reply still parses into untagged paragraphs.
    paragraphs, weaknesses = parse_draft_letter_paragraphs_output(
        {"draft_letter": "Dear Acme,\n\nI fit.\n\nRegards", "known_weaknesses": []}
    )
    assert [p["text"] for p in paragraphs] == ["Dear Acme,", "I fit.", "Regards"]
    assert all(p["stage"] is None and p["companies"] == [] for p in paragraphs)
    assert weaknesses == []

    with pytest.raises(ValueError):
        parse_draft_letter_paragraphs_output({"paragraphs": []})


def test_parse_paragraph_regenerate_output_json_and_bare():
    out = parse_paragraph_regenerate_output(
        '{"paragraph": {"text": "New middle.", "stage": "I_AM_GREAT", "companies": ["Firebolt"], "competences": ["Go"]}}'
    )
    assert out == {"stage": "I_AM_GREAT", "text": "New middle.", "companies": ["Firebolt"], "competences": ["Go"]}
    assert parse_paragraph_regenerate_output(">>>\nBare prose.\n<<<") == {
        "stage": None, "text": "Bare prose.", "companies": [], "competences": [],
    }
    with pytest.raises(ValueError):
        parse_paragraph_regenerate_output("")


def test_parse_paragraph_continue_output_tagged_and_legacy():
    out = parse_paragraph_continue_output(
        '{"paragraph": {"text": "Next.", "stage": "call to action", "companies": [], "competences": ["git"]}, "letter_complete": true}'
    )
    assert out == {"stage": "CALL_TO_ACTION", "text": "Next.", "companies": [], "competences": ["git"], "letter_complete": True}
    legacy = parse_paragraph_continue_output('{"paragraph": " Next. ", "letter_complete": false}')
    assert legacy["text"] == "Next." and legacy["letter_complete"] is False and legacy["stage"] is None
    bare = parse_paragraph_continue_output("Plain prose reply.")
    assert bare["text"] == "Plain prose reply." and bare["letter_complete"] is False
    with pytest.raises(ValueError):
        parse_paragraph_continue_output('{"paragraph": ""}')


def test_tagging_block_lists_stages_companies_competences():
    block = _tagging_block(["Python", "German"], ["Randstad", "Google"])
    assert "INTRO" in block and "WE_ARE_GREAT_TOGETHER" in block
    assert "Randstad, Google" in block
    assert "Python, German" in block
    empty = _tagging_block([], [])
    assert "(none extracted)" in empty and "(none known)" in empty
