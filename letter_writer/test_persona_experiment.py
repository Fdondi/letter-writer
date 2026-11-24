"""Persona-read experiment: readers per condition and the resampling stats (no API calls)."""
import pytest

from letter_writer.persona_experiment import conditions, stability
from letter_writer.persona_read import TAIL, reader_personas, variant_personas

META = {"job_title": "Data Engineer", "company_name": "Acme"}


def test_addressee_is_the_contact_role_else_the_hiring_manager():
    assert reader_personas(META, ("addressee",))[0]["system"] == reader_personas(META, ("manager",))[0]["system"]
    named = reader_personas({**META, "point_of_contact": {"role": "Head of Data"}}, ("addressee",))[0]
    assert named["label"] == "Head of Data" and "Head of Data at Acme" in named["system"]


def test_variants_are_distinct_versions_of_the_base_reader():
    base = reader_personas(META, ("addressee",))[0]
    variants = variant_personas(base, 20)
    assert len({v["system"] for v in variants}) == 20
    assert all(v["system"].startswith(base["system"][: -len(TAIL)]) and v["system"].endswith(TAIL) for v in variants)
    assert len(variant_personas(base, 60)) == 60  # past the 54 combinations they repeat


def test_each_condition_yields_the_requested_replies():
    for readers, samples in conditions(META, 20).values():
        assert len(readers) * samples == 20


def test_stability():
    st = stability({"a": [4.0, 4.2, 3.8, 4.0], "b": [2.0, 2.1, 1.9, 2.0]}, [2, 4])
    assert st[2]["same_best"] == 1.0 and st[4]["same_best"] == 1.0
    assert st[4]["se"]["a"] == pytest.approx(st[2]["se"]["a"] / 2 ** 0.5)
    assert "same_best" not in stability({"a": [1.0, 2.0]}, [2])[2]
