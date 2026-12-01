"""Mongo collection names for an ETD-Hub export save."""
from __future__ import annotations

import re
from typing import Dict, Optional

# Live ETD-Hub data. A collection_suffix writes a parallel set and leaves these in place.
ENTITY_COLLECTIONS = {
    "themes": "etd_themes",
    "documents": "etd_documents",
    "questions": "etd_questions",
    "answers": "etd_answers",
    "votes": "etd_votes",
    "experts": "etd_experts",
}
IMPORTS_COLLECTION = "etd_hub_imports"
_SUFFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")


def etd_collection_names(suffix: Optional[str]) -> Dict[str, str]:
    """Map entity names to Mongo collections. Empty suffix keeps the live collections."""
    if suffix is None or suffix == "":
        return dict(ENTITY_COLLECTIONS)
    if not _SUFFIX_RE.match(suffix):
        raise ValueError(
            "collection_suffix must start with a letter and contain only "
            "letters, digits, and underscores (max 40 characters)"
        )
    return {key: f"{name}_{suffix}" for key, name in ENTITY_COLLECTIONS.items()}
