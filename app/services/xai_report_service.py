import hashlib
import json
from typing import Optional, List
from datetime import datetime, timezone
from fastapi import UploadFile, HTTPException
from ..core.minio_client import minio_client
from ..models.xai_report import (
    XAIReportMetadata,
    XAIReportCreate,
    XAIReportResponse,
    ReportType,
    ExpertiseLevel
)
import logging

logger = logging.getLogger(__name__)


class XAIReportService:
    def __init__(self):
        self.client = None
        self.bucket_name = minio_client.bucket_name
        self.db = None

    async def initialize(self):
        """Initialize the XAI report service"""
        from ..core.database import get_database
        await minio_client.connect()
        self.client = minio_client.get_client()
        self.db = get_database()
        self.collection = self.db.xai_reports

    def generate_file_path(
        self,
        user_id: str,
        dataset_id: str,
        dataset_version: str,
        model_id: str,
        model_version: str,
        report_type: str,
        level: str
    ) -> str:
        """Generate organized path for XAI report with versioning"""
        # Format: xai_reports/{user_id}/{dataset_id}/{dataset_version}/{model_id}/{model_version}/{report_type}/{level}/report.html
        return f"xai_reports/{user_id}/{dataset_id}/{dataset_version}/{model_id}/{model_version}/{report_type}/{level}/report.html"

    def generate_json_file_path(
        self,
        user_id: str,
        dataset_id: str,
        dataset_version: str,
        model_id: str,
        model_version: str,
        report_type: str,
        level: str
    ) -> str:
        """JSON artifact stored beside report.html for the same report version."""
        html_path = self.generate_file_path(
            user_id, dataset_id, dataset_version, model_id, model_version, report_type, level
        )
        return html_path[: -len("report.html")] + "report.json"

    def _identity_query(self, report_data: XAIReportCreate) -> dict:
        return {
            "user_id": report_data.user_id,
            "dataset_id": report_data.dataset_id,
            "dataset_version": report_data.dataset_version,
            "model_id": report_data.model_id,
            "model_version": report_data.model_version,
            "report_type": report_data.report_type,
            "level": report_data.level,
        }

    def validate_json_artifact(self, filename: Optional[str], content_type: Optional[str], file_data: bytes) -> None:
        """Reject a JSON upload before any HTML report or stored object is touched."""
        if not filename or not str(filename).endswith(".json"):
            raise HTTPException(status_code=400, detail="Only JSON files are supported")
        media_type = (content_type or "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            raise HTTPException(
                status_code=400,
                detail="JSON report content type must be application/json",
            )
        try:
            parsed = json.loads(file_data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HTTPException(status_code=400, detail="XAI JSON report is not valid JSON")
        if not isinstance(parsed, dict):
            raise HTTPException(status_code=400, detail="XAI JSON report must be a JSON object")

    def calculate_file_hash(self, file_data: bytes) -> str:
        """Calculate MD5 hash of file data"""
        return hashlib.md5(file_data).hexdigest()

    async def upload_report(
        self,
        file: UploadFile,
        report_data: XAIReportCreate
    ) -> XAIReportResponse:
        """Upload XAI report HTML file and store metadata"""
        try:
            # Read file data
            file_data = await file.read()
            file_size = len(file_data)

            # Validate it's an HTML file
            if not file.filename.endswith('.html'):
                raise HTTPException(status_code=400, detail="Only HTML files are supported")

            # Generate file path
            file_path = self.generate_file_path(
                report_data.user_id,
                report_data.dataset_id,
                report_data.dataset_version,
                report_data.model_id,
                report_data.model_version,
                report_data.report_type,
                report_data.level
            )

            # Calculate file hash
            file_hash = self.calculate_file_hash(file_data)

            # Check if report already exists (now includes versions)
            existing_report = await self.collection.find_one(self._identity_query(report_data))

            # Upload to MinIO
            from io import BytesIO
            self.client.put_object(
                bucket_name=self.bucket_name,
                object_name=file_path,
                data=BytesIO(file_data),
                length=file_size,
                content_type='text/html'
            )

            logger.info(f"XAI report uploaded successfully: {file_path}")

            # Create or update metadata
            metadata = {
                "user_id": report_data.user_id,
                "dataset_id": report_data.dataset_id,
                "dataset_version": report_data.dataset_version,
                "model_id": report_data.model_id,
                "model_version": report_data.model_version,
                "report_type": report_data.report_type,
                "level": report_data.level,
                "file_path": file_path,
                "file_size": file_size,
                "file_hash": file_hash,
                "custom_metadata": report_data.custom_metadata,
                "updated_at": datetime.now(tz=timezone.utc)
            }

            if existing_report:
                # Update existing report. $set does not remove a JSON artifact
                # that was stored before this HTML file arrived.
                metadata["created_at"] = existing_report["created_at"]
                await self.collection.update_one(
                    {"_id": existing_report["_id"]},
                    {"$set": metadata}
                )
                for key in ("json_file_path", "json_file_size", "json_file_hash"):
                    if existing_report.get(key) is not None:
                        metadata[key] = existing_report[key]
            else:
                # Create new report
                metadata["created_at"] = datetime.now(tz=timezone.utc)
                await self.collection.insert_one(metadata)

            return XAIReportResponse(**metadata)

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error uploading XAI report: {e}")
            raise HTTPException(status_code=500, detail=f"Failed to upload XAI report: {str(e)}")

    async def upload_json_report(
        self,
        file: UploadFile,
        report_data: XAIReportCreate
    ) -> XAIReportResponse:
        """Store report.json on the same report document. Does not publish Kafka events."""
        try:
            file_data = await file.read()
            self.validate_json_artifact(file.filename, file.content_type, file_data)
            file_size = len(file_data)
            json_file_path = self.generate_json_file_path(
                report_data.user_id,
                report_data.dataset_id,
                report_data.dataset_version,
                report_data.model_id,
                report_data.model_version,
                report_data.report_type,
                report_data.level,
            )
            json_file_hash = self.calculate_file_hash(file_data)
            identity = self._identity_query(report_data)
            existing_report = await self.collection.find_one(identity)

            from io import BytesIO
            self.client.put_object(
                bucket_name=self.bucket_name,
                object_name=json_file_path,
                data=BytesIO(file_data),
                length=file_size,
                content_type="application/json",
            )
            logger.info(f"XAI JSON report uploaded successfully: {json_file_path}")

            json_fields = {
                "json_file_path": json_file_path,
                "json_file_size": file_size,
                "json_file_hash": json_file_hash,
                "updated_at": datetime.now(tz=timezone.utc),
            }
            if existing_report:
                await self.collection.update_one(
                    {"_id": existing_report["_id"]},
                    {"$set": json_fields},
                )
            else:
                document = {
                    **identity,
                    "custom_metadata": report_data.custom_metadata,
                    "created_at": datetime.now(tz=timezone.utc),
                    **json_fields,
                }
                await self.collection.insert_one(document)

            stored = dict(await self.collection.find_one(identity))
            stored.pop("_id", None)
            return XAIReportResponse(**stored)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error uploading XAI JSON report: {e}")
            raise HTTPException(status_code=500, detail=f"Failed to upload XAI JSON report: {str(e)}")

    async def get_report(
        self,
        user_id: str,
        dataset_id: str,
        model_id: str,
        report_type: ReportType,
        level: ExpertiseLevel,
        dataset_version: str = None,
        model_version: str = None
    ) -> Optional[XAIReportResponse]:
        """Get specific XAI report metadata"""
        try:
            query = {
                "user_id": user_id,
                "dataset_id": dataset_id,
                "model_id": model_id,
                "report_type": report_type,
                "level": level
            }
            
            # Add version filters if provided
            if dataset_version:
                query["dataset_version"] = dataset_version
            if model_version:
                query["model_version"] = model_version
            
            # If no versions specified, get the latest one
            if not dataset_version and not model_version:
                cursor = self.collection.find(query).sort("created_at", -1).limit(1)
                reports = await cursor.to_list(length=1)
                report = reports[0] if reports else None
            else:
                report = await self.collection.find_one(query)

            if report:
                return XAIReportResponse(**report)
            return None

        except Exception as e:
            logger.error(f"Error retrieving XAI report: {e}")
            raise HTTPException(status_code=500, detail="Failed to retrieve XAI report")

    async def get_all_reports(
        self,
        user_id: str,
        dataset_id: str,
        model_id: str,
        dataset_version: str = None,
        model_version: str = None
    ) -> List[XAIReportResponse]:
        """Get all XAI reports for a specific model and dataset (optionally filtered by versions)"""
        try:
            query = {
                "user_id": user_id,
                "dataset_id": dataset_id,
                "model_id": model_id
            }
            
            # Add version filters if provided
            if dataset_version:
                query["dataset_version"] = dataset_version
            if model_version:
                query["model_version"] = model_version
            
            cursor = self.collection.find(query).sort("created_at", -1)
            reports = await cursor.to_list(length=None)
            return [XAIReportResponse(**report) for report in reports]

        except Exception as e:
            logger.error(f"Error retrieving XAI reports: {e}")
            raise HTTPException(status_code=500, detail="Failed to retrieve XAI reports")

    async def download_report(
        self,
        file_path: str
    ) -> bytes:
        """Download XAI report HTML file from MinIO"""
        try:
            response = self.client.get_object(self.bucket_name, file_path)
            return response.read()
        except Exception as e:
            logger.error(f"Error downloading XAI report: {e}")
            raise HTTPException(status_code=404, detail="XAI report file not found")

    async def delete_report(
        self,
        user_id: str,
        dataset_id: str,
        model_id: str,
        report_type: ReportType,
        level: ExpertiseLevel,
        dataset_version: str = None,
        model_version: str = None
    ) -> bool:
        """Delete XAI report and its file (specific version or latest if no versions specified)"""
        try:
            # Get report metadata
            report = await self.get_report(user_id, dataset_id, model_id, report_type, level, dataset_version, model_version)
            if not report:
                return False

            # Delete HTML and JSON artifacts. A missing object does not keep the other.
            for object_path in (report.file_path, report.json_file_path):
                if not object_path:
                    continue
                try:
                    self.client.remove_object(self.bucket_name, object_path)
                    logger.info(f"Deleted XAI report file: {object_path}")
                except Exception as e:
                    logger.warning(f"Failed to delete file from MinIO: {e}")

            # Delete the same document whose files were removed.
            query = {
                "user_id": user_id,
                "dataset_id": dataset_id,
                "dataset_version": report.dataset_version,
                "model_id": model_id,
                "model_version": report.model_version,
                "report_type": report_type,
                "level": level,
            }
            result = await self.collection.delete_one(query)
            return result.deleted_count > 0

        except Exception as e:
            logger.error(f"Error deleting XAI report: {e}")
            raise HTTPException(status_code=500, detail="Failed to delete XAI report")


# Global XAI report service instance
xai_report_service = XAIReportService()

