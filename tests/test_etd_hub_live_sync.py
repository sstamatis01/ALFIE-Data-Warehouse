"""Copying an ETD-Hub snapshot onto the live collections."""
import asyncio

from app.services.etd_hub_live_sync import copy_snapshot_onto_live


class _Cursor:
    def __init__(self, docs):
        self._docs = list(docs)

    async def to_list(self, length=None):
        return list(self._docs)


class _Collection:
    def __init__(self, docs=None):
        self.docs = list(docs or [])

    def find(self, *args, **kwargs):
        return _Cursor(self.docs)

    async def delete_many(self, query):
        self.docs.clear()

    async def insert_many(self, docs):
        self.docs.extend(docs)


class _Db:
    def __init__(self):
        self.cols = {}

    def __getitem__(self, name):
        if name not in self.cols:
            self.cols[name] = _Collection()
        return self.cols[name]

    def __setitem__(self, name, collection):
        self.cols[name] = collection


def test_snapshot_replaces_live_collections_including_an_empty_one():
    db = _Db()
    db["etd_themes"] = _Collection([{"theme_id": 1, "name": "old"}])
    db["etd_documents"] = _Collection([{"document_id": 9}])
    db["etd_themes_export_2026_12"] = _Collection(
        [{"theme_id": 16, "name": "december"}]
    )
    db["etd_documents_export_2026_12"] = _Collection([])

    copied = asyncio.run(
        copy_snapshot_onto_live(
            db,
            {
                "themes": "etd_themes_export_2026_12",
                "documents": "etd_documents_export_2026_12",
                "questions": "etd_questions",
                "answers": "etd_answers",
                "votes": "etd_votes",
                "experts": "etd_experts",
            },
        )
    )

    assert copied == ["etd_themes", "etd_documents"]
    assert db["etd_themes"].docs == [{"theme_id": 16, "name": "december"}]
    assert db["etd_documents"].docs == []
    assert db["etd_themes_export_2026_12"].docs == [{"theme_id": 16, "name": "december"}]


def test_live_source_names_are_left_in_place():
    db = _Db()
    db["etd_themes"] = _Collection([{"theme_id": 1}])

    copied = asyncio.run(
        copy_snapshot_onto_live(
            db,
            {
                "themes": "etd_themes",
                "documents": "etd_documents",
                "questions": "etd_questions",
                "answers": "etd_answers",
                "votes": "etd_votes",
                "experts": "etd_experts",
            },
        )
    )

    assert copied == []
    assert db["etd_themes"].docs == [{"theme_id": 1}]
