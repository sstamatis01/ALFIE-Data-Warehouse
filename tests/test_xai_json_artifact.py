"""JSON artifact stored on the same XAI report as report.html."""
import asyncio
import json
import sys
import types

import pytest
from fastapi import HTTPException
from pydantic import BaseModel

# The service imports settings, and this environment has no pydantic-settings install.
if "pydantic_settings" not in sys.modules:
    _settings_mod = types.ModuleType("pydantic_settings")
    _settings_mod.BaseSettings = BaseModel
    sys.modules["pydantic_settings"] = _settings_mod

from app.models.xai_report import ExpertiseLevel, ReportType, XAIReportCreate
from app.services.xai_report_service import XAIReportService


JSON_BODY = {
    "metrics": {},
    "feature_importance": [],
    "charts": {
        "confusion_matrix": {},
        "roc_curve": {},
        "residuals": {},
        "shap_summary": {},
        "pca": {},
    },
    "data_analysis": {
        "data_info": {},
        "column_info": {},
        "analysis": {},
    },
}


class _Upload:
    def __init__(self, filename, content_type, data: bytes):
        self.filename = filename
        self.content_type = content_type
        self._data = data

    async def read(self):
        return self._data


class _Minio:
    def __init__(self):
        self.puts = []
        self.removed = []

    def put_object(self, **kwargs):
        self.puts.append(kwargs)

    def remove_object(self, bucket, object_name):
        self.removed.append(object_name)


class _Collection:
    def __init__(self):
        self.docs = []

    def _match(self, doc, query):
        return all(doc.get(key) == value for key, value in query.items())

    async def find_one(self, query):
        for doc in self.docs:
            if self._match(doc, query):
                return doc
        return None

    async def insert_one(self, doc):
        stored = dict(doc)
        stored["_id"] = len(self.docs) + 1
        self.docs.append(stored)

    async def update_one(self, query, update):
        doc = await self.find_one(query)
        doc.update(update["$set"])

    async def delete_one(self, query):
        before = len(self.docs)
        self.docs = [doc for doc in self.docs if not self._match(doc, query)]

        class _Result:
            deleted_count = before - len(self.docs)

        return _Result()


def _service():
    service = XAIReportService()
    service.client = _Minio()
    service.bucket_name = "test-bucket"
    service.collection = _Collection()
    return service


def _report_data():
    return XAIReportCreate(
        user_id="user-1",
        dataset_id="dataset-1",
        dataset_version="v2",
        model_id="model-1",
        model_version="v1",
        report_type=ReportType.MODEL_EXPLANATION,
        level=ExpertiseLevel.BEGINNER,
    )


def test_json_path_uses_the_html_version_prefix():
    service = XAIReportService()
    html_path = service.generate_file_path(
        "user-1", "dataset-1", "v2", "model-1", "v1", "model_explanation", "beginner"
    )
    json_path = service.generate_json_file_path(
        "user-1", "dataset-1", "v2", "model-1", "v1", "model_explanation", "beginner"
    )
    assert html_path.endswith("/report.html")
    assert json_path == html_path[: -len("report.html")] + "report.json"


def test_invalid_json_does_not_replace_an_existing_html_report():
    service = _service()
    service.collection.docs.append({
        "_id": 1,
        "user_id": "user-1",
        "file_path": "xai_reports/user-1/report.html",
        "file_size": 12,
    })

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            service.upload_json_report(
                _Upload("report.json", "application/json", b"not-json"),
                _report_data(),
            )
        )

    assert exc.value.status_code == 400
    assert service.client.puts == []
    assert service.collection.docs[0]["file_path"].endswith("report.html")
    assert "json_file_path" not in service.collection.docs[0]


def test_json_before_html_is_attached_when_html_creates_the_record():
    service = _service()
    payload = json.dumps(JSON_BODY).encode("utf-8")

    json_result = asyncio.run(
        service.upload_json_report(
            _Upload("report.json", "application/json; charset=utf-8", payload),
            _report_data(),
        )
    )
    assert json_result.file_path is None
    assert json_result.json_file_path.endswith("/model_explanation/beginner/report.json")

    html_result = asyncio.run(
        service.upload_report(
            _Upload("report.html", "text/html", b"<html></html>"),
            _report_data(),
        )
    )

    assert html_result.file_path.endswith("/report.html")
    assert html_result.json_file_path == json_result.json_file_path
    stored = service.collection.docs[0]
    assert stored["file_path"].endswith("/report.html")
    assert stored["json_file_path"].endswith("/report.json")
    assert len(service.collection.docs) == 1


def test_json_upload_fills_json_fields_on_an_existing_html_report():
    service = _service()
    asyncio.run(
        service.upload_report(
            _Upload("report.html", "text/html", b"<html>report</html>"),
            _report_data(),
        )
    )
    html_path = service.collection.docs[0]["file_path"]
    html_hash = service.collection.docs[0]["file_hash"]

    result = asyncio.run(
        service.upload_json_report(
            _Upload("metrics.json", "application/json", json.dumps(JSON_BODY).encode("utf-8")),
            _report_data(),
        )
    )

    stored = service.collection.docs[0]
    assert stored["file_path"] == html_path
    assert stored["file_hash"] == html_hash
    assert result.json_file_path.endswith("/report.json")
    assert stored["json_file_size"] == len(json.dumps(JSON_BODY).encode("utf-8"))
    assert service.client.puts[-1]["content_type"] == "application/json"


def test_delete_removes_html_and_json_objects():
    service = _service()
    asyncio.run(
        service.upload_report(
            _Upload("report.html", "text/html", b"<html>report</html>"),
            _report_data(),
        )
    )
    asyncio.run(
        service.upload_json_report(
            _Upload("report.json", "application/json", json.dumps(JSON_BODY).encode("utf-8")),
            _report_data(),
        )
    )

    deleted = asyncio.run(
        service.delete_report(
            "user-1",
            "dataset-1",
            "model-1",
            ReportType.MODEL_EXPLANATION,
            ExpertiseLevel.BEGINNER,
            "v2",
            "v1",
        )
    )

    assert deleted is True
    assert service.collection.docs == []
    assert any(path.endswith("/report.html") for path in service.client.removed)
    assert any(path.endswith("/report.json") for path in service.client.removed)
