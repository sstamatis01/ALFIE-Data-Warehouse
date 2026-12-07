from fastapi import APIRouter, HTTPException, UploadFile, File, Query
from typing import Dict, Any, List, Optional
import json
import logging
import uuid
from datetime import datetime, timezone

from ..core.config import settings
from ..services.etd_hub_collections import (
    ENTITY_COLLECTIONS,
    IMPORTS_COLLECTION,
    etd_collection_names,
)
from ..services.etd_hub_live_sync import copy_snapshot_onto_live
from ..services.kafka_service import kafka_producer_service

from ..models.etd_hub import (
    Theme, Document, Question, Answer, Vote, Expert,
    ThemeCreate, DocumentCreate, QuestionCreate, AnswerCreate, VoteCreate, ExpertCreate,
    ProblemCategory, ModelCategory, DomainCategory, AreaOfExpertise
)
from ..services.etd_hub_service import etd_hub_service
from ..services.etd_hub_excel_import_service import load_excel_to_import_dict

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/etd-hub/import", tags=["ETD-Hub Import"])


class ETDHubDataImporter:
    def __init__(self):
        self.themes_collection = None
        self.documents_collection = None
        self.questions_collection = None
        self.answers_collection = None
        self.votes_collection = None
        self.experts_collection = None
        self.imports_collection = None
        self.collection_names: Dict[str, str] = dict(ENTITY_COLLECTIONS)
        self.last_audit: Optional[Dict[str, Any]] = None

    async def initialize(self):
        """Bind the live ETD-Hub collections."""
        await self.bind_collections(None)

    async def bind_collections(self, collection_suffix: Optional[str]) -> Dict[str, str]:
        """Point this importer at the live collections or a named parallel set."""
        from ..core.database import get_database
        names = etd_collection_names(collection_suffix)
        db = get_database()
        self.collection_names = names
        self.themes_collection = db[names["themes"]]
        self.documents_collection = db[names["documents"]]
        self.questions_collection = db[names["questions"]]
        self.answers_collection = db[names["answers"]]
        self.votes_collection = db[names["votes"]]
        self.experts_collection = db[names["experts"]]
        self.imports_collection = db[IMPORTS_COLLECTION]
        self._db = db
        return names

    def parse_created_at(self, date_str: str) -> datetime:
        """Parse ISO date string to datetime object"""
        try:
            if date_str.endswith('Z'):
                date_str = date_str[:-1] + '+00:00'
            return datetime.fromisoformat(date_str)
        except Exception as e:
            logger.warning(f"Failed to parse date '{date_str}': {e}")
            return datetime.now(tz=timezone.utc)

    def map_problem_category(self, category: str) -> ProblemCategory:
        """Map problem category string to enum"""
        category_map = {
            "AI BIAS": ProblemCategory.AI_BIAS,
            "PRIVACY": ProblemCategory.PRIVACY,
            "TRANSPARENCY": ProblemCategory.TRANSPARENCY,
            "ACCOUNTABILITY": ProblemCategory.ACCOUNTABILITY,
            "FAIRNESS": ProblemCategory.FAIRNESS,
        }
        return category_map.get(category, ProblemCategory.OTHER)

    def map_model_category(self, category: str) -> ModelCategory:
        """Map model category string to enum"""
        category_map = {
            "Machine Learning": ModelCategory.MACHINE_LEARNING,
            "Machine Vision": ModelCategory.MACHINE_VISION,
            "LLM": ModelCategory.LLM,
            "NLP": ModelCategory.NLP,
            "Computer Vision": ModelCategory.COMPUTER_VISION,
            "Recommendation": ModelCategory.RECOMMENDATION,
        }
        return category_map.get(category, ModelCategory.OTHER)

    def map_domain_category(self, category: str) -> DomainCategory:
        """Map domain category string to enum"""
        category_map = {
            "Justice": DomainCategory.JUSTICE,
            "Health": DomainCategory.HEALTH,
            "Finance": DomainCategory.FINANCE,
            "Education": DomainCategory.EDUCATION,
            "Social": DomainCategory.SOCIAL,
            "Social Media": DomainCategory.SOCIAL_MEDIA,
            "Transport": DomainCategory.TRANSPORT,
            "Urban Planning": DomainCategory.URBAN_PLANNING,
            "Marketing & Sales": DomainCategory.MARKETING_SALES,
        }
        return category_map.get(category, DomainCategory.OTHER)

    def map_area_of_expertise(self, area: str) -> AreaOfExpertise:
        """Map area of expertise string to enum"""
        area_map = {
            "AI Expert": AreaOfExpertise.AI_EXPERT,
            "AI Ethics Expert": AreaOfExpertise.AI_ETHICS_EXPERT,
            "Research": AreaOfExpertise.RESEARCH,
            "Legal Professional": AreaOfExpertise.LEGAL_PROFESSIONAL,
            "Policy": AreaOfExpertise.POLICY,
            "NGO": AreaOfExpertise.NGO,
            "Enterprise": AreaOfExpertise.ENTERPRISE,
            "Citizen": AreaOfExpertise.CITIZEN,
        }
        return area_map.get(area, AreaOfExpertise.OTHER)

    async def import_themes(self, themes_data: List[Dict[str, Any]]) -> int:
        """Import themes data"""
        logger.info(f"Importing {len(themes_data)} themes...")
        logger.info(f"Themes collection: {self.themes_collection}")
        
        imported_count = 0
        for theme_data in themes_data:
            try:
                logger.info(f"Processing theme: {theme_data.get('id', 'unknown')}")
                
                # Create a copy and map fields
                mapped_data = theme_data.copy()
                
                # Map 'id' to 'theme_id' when present (JSON bulk); Excel uses theme_id directly
                if "id" in mapped_data and "theme_id" not in mapped_data:
                    mapped_data["theme_id"] = mapped_data["id"]
                    del mapped_data["id"]
                
                # Ensure required fields are present
                if 'views' not in mapped_data:
                    mapped_data['views'] = 0
                if 'created_at' in mapped_data:
                    mapped_data['created_at'] = self.parse_created_at(mapped_data['created_at'])
                else:
                    mapped_data['created_at'] = datetime.now(tz=timezone.utc)
                
                mapped_data["problem_category"] = self.map_problem_category(
                    mapped_data.get("problem_category", "OTHER")
                ).value
                mapped_data["model_category"] = self.map_model_category(
                    mapped_data.get("model_category", "OTHER")
                ).value
                mapped_data["domain_category"] = self.map_domain_category(
                    mapped_data.get("domain_category", "OTHER")
                ).value
                
                logger.info(f"Mapped data: {mapped_data}")
                
                # Insert the complete data directly (not using Create model)
                result = await self.themes_collection.insert_one(mapped_data)
                logger.info(f"Insert result: {result}")
                imported_count += 1
                
            except Exception as e:
                logger.error(f"Failed to import theme {theme_data.get('id', 'unknown')}: {e}")
                import traceback
                logger.error(f"Traceback: {traceback.format_exc()}")
        
        logger.info(f"Successfully imported {imported_count} themes")
        return imported_count

    async def import_documents(self, documents_data: List[Dict[str, Any]]) -> int:
        """Import documents data"""
        logger.info(f"Importing {len(documents_data)} documents...")
        
        imported_count = 0
        for document_data in documents_data:
            try:
                # Create a copy and map fields
                mapped_data = document_data.copy()
                
                # Map 'id' to 'document_id' and remove 'id' completely
                if 'id' in mapped_data:
                    mapped_data['document_id'] = mapped_data['id']
                    del mapped_data['id']
                
                # Ensure required fields are present
                if 'created_at' in mapped_data:
                    mapped_data['created_at'] = self.parse_created_at(mapped_data['created_at'])
                else:
                    mapped_data['created_at'] = datetime.now(tz=timezone.utc)
                
                # Insert the complete data directly
                await self.documents_collection.insert_one(mapped_data)
                imported_count += 1
                
            except Exception as e:
                logger.error(f"Failed to import document {document_data.get('id', 'unknown')}: {e}")
        
        logger.info(f"Successfully imported {imported_count} documents")
        return imported_count

    async def import_questions(self, questions_data: List[Dict[str, Any]]) -> int:
        """Import questions data"""
        logger.info(f"Importing {len(questions_data)} questions...")
        
        imported_count = 0
        for question_data in questions_data:
            try:
                # Create a copy and map fields
                mapped_data = question_data.copy()
                
                # Map 'id' to 'question_id' and remove 'id' completely
                if 'id' in mapped_data:
                    mapped_data['question_id'] = mapped_data['id']
                    del mapped_data['id']
                
                # Ensure required fields are present
                if 'views' not in mapped_data:
                    mapped_data['views'] = 0
                if 'created_at' in mapped_data:
                    mapped_data['created_at'] = self.parse_created_at(mapped_data['created_at'])
                else:
                    mapped_data['created_at'] = datetime.now(tz=timezone.utc)
                
                # Insert the complete data directly
                await self.questions_collection.insert_one(mapped_data)
                imported_count += 1
                
            except Exception as e:
                logger.error(f"Failed to import question {question_data.get('id', 'unknown')}: {e}")
        
        logger.info(f"Successfully imported {imported_count} questions")
        return imported_count

    async def import_answers(self, answers_data: List[Dict[str, Any]]) -> int:
        """Import answers data"""
        logger.info(f"Importing {len(answers_data)} answers...")
        
        imported_count = 0
        for answer_data in answers_data:
            try:
                # Create a copy and map fields
                mapped_data = answer_data.copy()
                
                # Map 'id' to 'answer_id' and remove 'id' completely
                if 'id' in mapped_data:
                    mapped_data['answer_id'] = mapped_data['id']
                    del mapped_data['id']
                
                # Ensure required fields are present
                if 'created_at' in mapped_data:
                    mapped_data['created_at'] = self.parse_created_at(mapped_data['created_at'])
                else:
                    mapped_data['created_at'] = datetime.now(tz=timezone.utc)
                
                # Insert the complete data directly
                await self.answers_collection.insert_one(mapped_data)
                imported_count += 1
                
            except Exception as e:
                logger.error(f"Failed to import answer {answer_data.get('id', 'unknown')}: {e}")
        
        logger.info(f"Successfully imported {imported_count} answers")
        return imported_count

    async def import_votes(self, votes_data: List[Dict[str, Any]]) -> int:
        """Import votes data"""
        logger.info(f"Importing {len(votes_data)} votes...")
        
        imported_count = 0
        for vote_data in votes_data:
            try:
                # Create a copy and map fields
                mapped_data = vote_data.copy()
                
                # Map 'id' to 'vote_id' and remove 'id' completely
                if 'id' in mapped_data:
                    mapped_data['vote_id'] = mapped_data['id']
                    del mapped_data['id']
                
                # Ensure required fields are present
                if 'created_at' in mapped_data:
                    mapped_data['created_at'] = self.parse_created_at(mapped_data['created_at'])
                else:
                    mapped_data['created_at'] = datetime.now(tz=timezone.utc)
                if 'updated_at' in mapped_data:
                    mapped_data['updated_at'] = self.parse_created_at(mapped_data['updated_at'])
                else:
                    mapped_data['updated_at'] = datetime.now(tz=timezone.utc)
                
                # Insert the complete data directly
                await self.votes_collection.insert_one(mapped_data)
                imported_count += 1
                
            except Exception as e:
                logger.error(f"Failed to import vote {vote_data.get('id', 'unknown')}: {e}")
        
        logger.info(f"Successfully imported {imported_count} votes")
        return imported_count

    async def import_experts(self, experts_data: List[Dict[str, Any]]) -> int:
        """Import experts data"""
        logger.info(f"Importing {len(experts_data)} experts...")
        
        imported_count = 0
        for expert_data in experts_data:
            try:
                # Create a copy and map fields
                mapped_data = expert_data.copy()
                
                # Map 'id' to 'expert_id' and remove 'id' completely
                if 'id' in mapped_data:
                    mapped_data['expert_id'] = mapped_data['id']
                    del mapped_data['id']
                
                # Ensure required fields are present
                if 'date_joined' in mapped_data:
                    mapped_data['date_joined'] = self.parse_created_at(mapped_data['date_joined'])
                else:
                    mapped_data['date_joined'] = datetime.now(tz=timezone.utc)
                
                mapped_data["area_of_expertise"] = self.map_area_of_expertise(
                    mapped_data.get("area_of_expertise", "OTHER")
                ).value
                
                # Insert the complete data directly
                await self.experts_collection.insert_one(mapped_data)
                imported_count += 1
                
            except Exception as e:
                logger.error(f"Failed to import expert {expert_data.get('id', 'unknown')}: {e}")
        
        logger.info(f"Successfully imported {imported_count} experts")
        return imported_count

    async def clear_existing_data(self):
        """Clear existing ETD-Hub data"""
        logger.info("Clearing existing ETD-Hub data...")
        
        await self.themes_collection.delete_many({})
        await self.documents_collection.delete_many({})
        await self.questions_collection.delete_many({})
        await self.answers_collection.delete_many({})
        await self.votes_collection.delete_many({})
        await self.experts_collection.delete_many({})
        
        logger.info("Existing data cleared")

    async def _next_version_number(self) -> int:
        latest = await self.imports_collection.find_one(sort=[("version_number", -1)])
        return int((latest or {}).get("version_number") or 0) + 1

    async def _record_import(
        self,
        *,
        results: Dict[str, int],
        clear_existing: bool,
        audit: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Store who saved this export, when, and which collections received it."""
        audit = audit or {}
        version_number = await self._next_version_number()
        requested = (audit.get("version") or "").strip()
        record = {
            "import_id": str(uuid.uuid4()),
            "version_number": version_number,
            "version": requested or f"v{version_number}",
            "uploaded_by": (audit.get("uploaded_by") or "unspecified").strip() or "unspecified",
            "source": audit.get("source") or "unknown",
            "filename": audit.get("filename"),
            "clear_existing": clear_existing,
            "collection_suffix": audit.get("collection_suffix") or None,
            "collections": dict(self.collection_names),
            "counts": results,
            "total_imported": sum(results.values()),
            "created_at": datetime.now(tz=timezone.utc).isoformat(),
            "live_promoted": True,
        }
        await self.imports_collection.insert_one(dict(record))
        published = await kafka_producer_service.send_etd_hub_import_event(record)
        record["kafka_published"] = published
        await self.imports_collection.update_one(
            {"import_id": record["import_id"]},
            {"$set": {"kafka_published": published}},
        )
        self.last_audit = record
        return record

    async def import_data(
        self,
        data: Dict[str, Any],
        clear_existing: bool = True,
        audit: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, int]:
        """Import all ETD-Hub data into the collections selected by audit.collection_suffix."""
        try:
            suffix = (audit or {}).get("collection_suffix")
            await self.bind_collections(suffix)

            if clear_existing:
                await self.clear_existing_data()
            
            results = {}
            
            # Import experts first (referenced by themes/questions), then themes, etc.
            if "Expert" in data and data["Expert"]:
                results["experts"] = await self.import_experts(data["Expert"])
            if "Theme" in data and data["Theme"]:
                results["themes"] = await self.import_themes(data["Theme"])
            if "Document" in data and data["Document"]:
                results["documents"] = await self.import_documents(data["Document"])
            if "Question" in data and data["Question"]:
                results["questions"] = await self.import_questions(data["Question"])
            if "Answer" in data and data["Answer"]:
                results["answers"] = await self.import_answers(data["Answer"])
            if "Vote" in data and data["Vote"]:
                results["votes"] = await self.import_votes(data["Vote"])
            
            total_imported = sum(results.values())
            logger.info(f"Import completed! Total records imported: {total_imported}")
            await copy_snapshot_onto_live(self._db, self.collection_names)
            await self._record_import(results=results, clear_existing=clear_existing, audit=audit)

            return results
            
        except Exception as e:
            logger.error(f"Import failed: {e}")
            raise

    async def import_from_excel_path(
        self,
        path: str,
        clear_existing: bool = True,
        audit: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, int]:
        """Import ETD-Hub data from an export-format Excel file."""
        data = load_excel_to_import_dict(path)
        if not data:
            raise ValueError(f"No importable ETD-Hub sheets in {path}")
        return await self.import_data(data, clear_existing=clear_existing, audit=audit)

    async def promote_latest_import_to_live(self) -> Optional[str]:
        """Copy the newest saved snapshot onto the live collections, once.

        Imports recorded before this promotion existed have no live_promoted
        flag. The next API startup applies that latest row, which is how the
        December 2026 snapshot becomes what the read endpoints return.
        """
        await self.bind_collections(None)
        latest = await self.imports_collection.find_one(sort=[("version_number", -1)])
        if not latest or latest.get("live_promoted"):
            return None
        source = latest.get("collections") or {}
        await copy_snapshot_onto_live(self._db, source)
        await self.imports_collection.update_one(
            {"import_id": latest["import_id"]},
            {"$set": {"live_promoted": True}},
        )
        logger.info(
            "Promoted ETD-Hub import %s version %s onto the live collections",
            latest.get("import_id"),
            latest.get("version"),
        )
        return latest.get("import_id")

    async def list_imports(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Newest import records first. The registry itself is not versioned away."""
        await self.bind_collections(None)
        cursor = self.imports_collection.find({}, {"_id": 0}).sort("version_number", -1).limit(limit)
        return await cursor.to_list(length=limit)


# Global importer instance
importer = ETDHubDataImporter()


def _audit_kwargs(
    uploaded_by: str,
    source: str,
    filename: Optional[str],
    collection_suffix: Optional[str],
    version: Optional[str],
) -> Dict[str, Any]:
    return {
        "uploaded_by": uploaded_by,
        "source": source,
        "filename": filename,
        "collection_suffix": collection_suffix,
        "version": version,
    }


def _import_response(message: str, results: Dict[str, int]) -> Dict[str, Any]:
    audit = importer.last_audit or {}
    return {
        "message": message,
        "results": results,
        "total_imported": sum(results.values()),
        "import_id": audit.get("import_id"),
        "version": audit.get("version"),
        "uploaded_by": audit.get("uploaded_by"),
        "created_at": audit.get("created_at"),
        "collections": audit.get("collections"),
        "kafka_topic": settings.kafka_etd_hub_import_topic,
        "kafka_published": audit.get("kafka_published", False),
    }


@router.get("/history")
async def list_import_history(limit: int = Query(50, ge=1, le=200)):
    """List ETD-Hub import versions, newest first."""
    try:
        imports = await importer.list_imports(limit=limit)
        return {"imports": imports, "count": len(imports)}
    except Exception as e:
        logger.error(f"Failed to list ETD-Hub imports: {e}")
        raise HTTPException(status_code=500, detail="Failed to list ETD-Hub imports")


@router.post("/upload-excel")
async def import_from_excel_file(
    file: UploadFile = File(...),
    clear_existing: bool = True,
    uploaded_by: str = Query(..., min_length=1, max_length=200, description="Who is saving this export"),
    collection_suffix: Optional[str] = Query(
        None,
        description="Also keep etd_themes_<suffix> and the other five collections. The import is then copied onto the live collections",
    ),
    version: Optional[str] = Query(None, max_length=40, description="Optional version label; otherwise v1, v2, ..."),
):
    """Import ETD-Hub data from an Excel file (same format as GET /etd-hub/export/excel)."""
    import tempfile
    import os

    try:
        name = (file.filename or "").lower()
        if not name.endswith((".xlsx", ".xls")):
            raise HTTPException(
                status_code=400,
                detail="File must be an Excel file (.xlsx or .xls)",
            )

        suffix = ".xlsx" if name.endswith(".xlsx") else ".xls"
        content = await file.read()
        await importer.initialize()

        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(content)
            tmp_path = tmp.name

        try:
            results = await importer.import_from_excel_path(
                tmp_path,
                clear_existing=clear_existing,
                audit=_audit_kwargs(
                    uploaded_by, "excel", file.filename, collection_suffix, version
                ),
            )
        finally:
            os.unlink(tmp_path)

        return _import_response("Data imported successfully from Excel", results)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Excel import failed: {e}")
        raise HTTPException(status_code=500, detail=f"Import failed: {str(e)}")


@router.post("/upload-json")
async def import_from_json_file(
    file: UploadFile = File(...),
    clear_existing: bool = True,
    uploaded_by: str = Query(..., min_length=1, max_length=200, description="Who is saving this export"),
    collection_suffix: Optional[str] = Query(None),
    version: Optional[str] = Query(None, max_length=40),
):
    """Import ETD-Hub data from uploaded JSON file"""
    try:
        if not file.filename.endswith('.json'):
            raise HTTPException(status_code=400, detail="File must be a JSON file")
        
        # Read file content
        content = await file.read()
        data = json.loads(content.decode('utf-8'))
        
        # Initialize importer
        await importer.initialize()
        
        # Import data
        results = await importer.import_data(
            data,
            clear_existing=clear_existing,
            audit=_audit_kwargs(uploaded_by, "json_file", file.filename, collection_suffix, version),
        )
        
        return _import_response("Data imported successfully", results)
        
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON file")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Import failed: {e}")
        raise HTTPException(status_code=500, detail=f"Import failed: {str(e)}")


@router.post("/import-data")
async def import_from_data(
    data: Dict[str, Any],
    clear_existing: bool = True,
    uploaded_by: str = Query(..., min_length=1, max_length=200, description="Who is saving this export"),
    collection_suffix: Optional[str] = Query(None),
    version: Optional[str] = Query(None, max_length=40),
):
    """Import ETD-Hub data from JSON data in request body"""
    try:
        results = await importer.import_data(
            data,
            clear_existing=clear_existing,
            audit=_audit_kwargs(uploaded_by, "json_body", None, collection_suffix, version),
        )
        
        return _import_response("Data imported successfully", results)
        
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Import failed: {e}")
        raise HTTPException(status_code=500, detail=f"Import failed: {str(e)}")


@router.delete("/clear-all")
async def clear_all_data():
    """Clear all ETD-Hub data"""
    try:
        await importer.initialize()
        await importer.clear_existing_data()
        
        return {"message": "All ETD-Hub data cleared successfully"}
        
    except Exception as e:
        logger.error(f"Clear data failed: {e}")
        raise HTTPException(status_code=500, detail=f"Clear data failed: {str(e)}")
