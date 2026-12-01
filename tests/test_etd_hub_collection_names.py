"""Collection names chosen when an ETD-Hub export is saved."""
import pytest

from app.services.etd_hub_collections import etd_collection_names


def test_empty_suffix_keeps_live_collections():
    names = etd_collection_names(None)
    assert names["themes"] == "etd_themes"
    assert names["documents"] == "etd_documents"
    assert names["experts"] == "etd_experts"
    assert etd_collection_names("") == names


def test_suffix_writes_a_parallel_set():
    names = etd_collection_names("review_2026_12")
    assert names == {
        "themes": "etd_themes_review_2026_12",
        "documents": "etd_documents_review_2026_12",
        "questions": "etd_questions_review_2026_12",
        "answers": "etd_answers_review_2026_12",
        "votes": "etd_votes_review_2026_12",
        "experts": "etd_experts_review_2026_12",
    }


@pytest.mark.parametrize("suffix", ["1bad", "has-dash", "has space", "a" * 41, "../etc"])
def test_suffix_must_be_a_safe_collection_tail(suffix):
    with pytest.raises(ValueError):
        etd_collection_names(suffix)
