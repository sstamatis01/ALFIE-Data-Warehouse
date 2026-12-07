from fastapi import APIRouter, HTTPException, Header, Query, Response
from fastapi.responses import HTMLResponse
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import anyio
import logging
from ..models.bias_report import (
    BiasReportCreate,
    BiasReportResponse,
    ProtectedAttributeCandidatesRequest,
    ProtectedAttributeCandidatesResponse,
    ProtectedAttributeCandidate,
)
from ..services.bias_report_service import bias_report_service
from ..services.kafka_service import kafka_producer_service
from ..services.transformation_report_service import transformation_report_service
from ..services.fairness_profile import detect_protected_attribute_candidates
from ..services.report_pdf import (
    ReportConfig,
    build_model_bias_html,
    build_model_bias_pdf,
    build_report_html,
    build_report_pdf,
)
from ..services.model_bias_service import model_bias_service
from ..models.model_bias import ModelBiasAuditRequest, ModelBiasAuditResponse
from ..core.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/bias-reports", tags=["bias-reports"])


@router.post(
    "/protected-attribute-candidates",
    response_model=ProtectedAttributeCandidatesResponse,
)
async def protected_attribute_candidates(payload: ProtectedAttributeCandidatesRequest):
    """
    Heuristic scan of column headers for likely protected attributes
    (sex/gender, ethnicity, age, …). Used by Agentic Core to propose questions
    to the user before emitting bias-trigger with ``protected_attributes``.
    """
    found = detect_protected_attribute_candidates(
        payload.columns, exclude=payload.exclude
    )
    return ProtectedAttributeCandidatesResponse(
        candidates=[ProtectedAttributeCandidate(**c) for c in found]
    )


@router.post("/model-audit", response_model=ModelBiasAuditResponse)
async def run_model_bias_audit(payload: ModelBiasAuditRequest):
    """
    Score a stored tabular classification model and audit its predictions with Aequitas.

    Protected attributes default to those stored on the dataset bias report.
    The result is saved and returned.
    """
    return await model_bias_service.run_audit(payload)


@router.get("/model-audit/{user_id}/{model_id}", response_model=ModelBiasAuditResponse)
async def get_model_bias_audit(user_id: str, model_id: str):
    """Return the latest saved Aequitas audit for this model."""
    found = await model_bias_service.get_latest(user_id, model_id)
    if not found:
        raise HTTPException(status_code=404, detail=f"Model bias audit not found for model {model_id}")
    return found


def _report_zone(tz: Optional[str]) -> str:
    zone = tz or settings.report_timezone
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise HTTPException(status_code=400, detail=f"Unknown timezone: {zone}")
    return zone


def _disposition(download: bool) -> str:
    return "attachment" if download else "inline"


async def _model_audit_inputs(user_id: str, model_id: str, include_dataset_bias: bool, tz: Optional[str]):
    audit = await model_bias_service.get_latest(user_id, model_id)
    if not audit:
        raise HTTPException(status_code=404, detail=f"No model bias audit found for model {model_id}")
    zone = _report_zone(tz)
    bias_doc = None
    if include_dataset_bias and audit.dataset_id:
        bias = await bias_report_service.get_report(user_id, audit.dataset_id, None)   # latest version
        bias_doc = bias.model_dump() if bias else None
    return audit, audit.model_dump(), bias_doc, ReportConfig(timezone=zone)


@router.get(
    "/model-audit/{user_id}/{model_id}/pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def get_model_bias_pdf(
    user_id: str,
    model_id: str,
    include_dataset_bias: bool = Query(True, description="Add the 'link to dataset bias findings' card when a dataset bias report exists"),
    tz: Optional[str] = Query(None, description="IANA timezone for displayed timestamps (default: REPORT_TIMEZONE)"),
    download: bool = Query(False, description="true = download attachment; false = inline"),
):
    """Render the latest stored Aequitas model bias audit for this model as a PDF."""
    audit, audit_doc, bias_doc, config = await _model_audit_inputs(user_id, model_id, include_dataset_bias, tz)
    try:
        pdf = await anyio.to_thread.run_sync(lambda: build_model_bias_pdf(audit_doc, bias_doc, config=config))
    except Exception as e:
        logger.error(f"Failed to render model bias PDF: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to render model bias PDF")

    fname = f"model_bias_{model_id}_{audit.model_version or 'latest'}.pdf"
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'{_disposition(download)}; filename="{fname}"'})


@router.get("/model-audit/{user_id}/{model_id}/html", response_class=HTMLResponse)
async def get_model_bias_html(
    user_id: str,
    model_id: str,
    include_dataset_bias: bool = Query(True, description="Add the 'link to dataset bias findings' card when a dataset bias report exists"),
    tz: Optional[str] = Query(None, description="IANA timezone for displayed timestamps (default: REPORT_TIMEZONE)"),
    download: bool = Query(False, description="true = download attachment; false = inline"),
):
    """Same model bias report as the PDF, as HTML that stacks on a phone screen."""
    audit, audit_doc, bias_doc, config = await _model_audit_inputs(user_id, model_id, include_dataset_bias, tz)
    try:
        html = await anyio.to_thread.run_sync(lambda: build_model_bias_html(audit_doc, bias_doc, config=config))
    except Exception as e:
        logger.error(f"Failed to render model bias HTML: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to render model bias HTML")

    fname = f"model_bias_{model_id}_{audit.model_version or 'latest'}.html"
    return HTMLResponse(content=html, headers={"Content-Disposition": f'{_disposition(download)}; filename="{fname}"'})


@router.post("/", response_model=BiasReportResponse)
async def create_or_update_bias_report(
    payload: BiasReportCreate,
    task_id: Optional[str] = Header(None, alias="X-Task-ID")
):
    try:
        report = await bias_report_service.upsert_report(payload, transformation_report_id=payload.transformation_report_id)
        
        # Send completion event if task_id is provided
        if task_id:
            try:
                await kafka_producer_service.send_bias_complete_event(
                    task_id=task_id,
                    dataset_id=payload.dataset_id,
                    dataset_version=payload.dataset_version,
                    user_id=payload.user_id,
                    bias_report_id=report.id,
                    success=True
                )
                logger.info(f"Bias completion event sent for task_id={task_id}")
            except Exception as e:
                logger.error(f"Failed to send bias completion event: {e}", exc_info=True)
        
        return report
    except HTTPException:
        raise
    except ValueError as e:
        # Send failure event if task_id is provided
        if task_id:
            try:
                await kafka_producer_service.send_bias_complete_event(
                    task_id=task_id,
                    dataset_id=payload.dataset_id,
                    dataset_version=payload.dataset_version,
                    user_id=payload.user_id,
                    bias_report_id="",
                    success=False,
                    error_message=str(e)
                )
                logger.info(f"Bias failure event sent for task_id={task_id}")
            except Exception as kafka_error:
                logger.error(f"Failed to send bias failure event: {kafka_error}", exc_info=True)
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to save bias report: {e}", exc_info=True)
        # Send failure event if task_id is provided
        if task_id:
            try:
                await kafka_producer_service.send_bias_complete_event(
                    task_id=task_id,
                    dataset_id=payload.dataset_id,
                    dataset_version=payload.dataset_version,
                    user_id=payload.user_id,
                    bias_report_id="",
                    success=False,
                    error_message="Failed to save bias report"
                )
                logger.info(f"Bias failure event sent for task_id={task_id}")
            except Exception as kafka_error:
                logger.error(f"Failed to send bias failure event: {kafka_error}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to save bias report: {str(e)}")


def _bias_not_found(dataset_id: str, version: Optional[str]) -> HTTPException:
    version_msg = f" version {version}" if version else ""
    return HTTPException(
        status_code=404,
        detail=f"Bias report not found for dataset {dataset_id}{version_msg}",
    )


async def _resolve_transformation(user_id: str, dataset_id: str, report: BiasReportResponse):
    """
    Find the transformation report for a bias report.

    1. mitigation.mitigated_dataset_version → get_report(user, dataset, version)
    2. else transformation_report_id → get_report_by_id
    3. else none
    """
    inner = report.report if isinstance(report.report, dict) else {}
    mitigation = inner.get("mitigation") if isinstance(inner, dict) else None
    version = None
    if isinstance(mitigation, dict):
        version = mitigation.get("mitigated_dataset_version")
    if version:
        found = await transformation_report_service.get_report(user_id, dataset_id, version)
        if found:
            return found
    if report.transformation_report_id:
        return await transformation_report_service.get_report_by_id(report.transformation_report_id)
    return None


async def _dataset_report_inputs(
    user_id: str,
    dataset_id: str,
    version: Optional[str],
    include_transformation: bool,
    include_model_bias: bool,
    tz: Optional[str],
):
    report = await bias_report_service.get_report(user_id, dataset_id, version)
    if not report:
        raise _bias_not_found(dataset_id, version)
    zone = _report_zone(tz)
    transformation = await _resolve_transformation(user_id, dataset_id, report) if include_transformation else None
    model_doc = None
    if include_model_bias:
        audit = await model_bias_service.get_latest_for_dataset(user_id, dataset_id)
        model_doc = audit.model_dump() if audit else None
    return (
        report,
        report.model_dump(),
        transformation.model_dump() if transformation else None,
        model_doc,
        ReportConfig(timezone=zone),
    )


@router.get(
    "/{user_id}/{dataset_id}/pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def get_bias_report_pdf(
    user_id: str,
    dataset_id: str,
    version: Optional[str] = Query(None, description="Dataset version of the bias report (default: latest)"),
    include_transformation: bool = Query(True, description="Merge the transformation report when one can be resolved"),
    include_model_bias: bool = Query(False, description="Append the latest model bias audit trained on this dataset"),
    tz: Optional[str] = Query(None, description="IANA timezone for displayed timestamps (default: REPORT_TIMEZONE)"),
    download: bool = Query(False, description="true = download attachment; false = inline"),
):
    """
    Render the stored bias report (and its transformation report, when present) as one PDF.
    """
    report, bias_doc, transformation_doc, model_doc, config = await _dataset_report_inputs(
        user_id, dataset_id, version, include_transformation, include_model_bias, tz
    )
    try:
        pdf = await anyio.to_thread.run_sync(
            lambda: build_report_pdf(bias_doc, transformation_doc, config=config, model_bias=model_doc)
        )
    except Exception as e:
        logger.error(f"Failed to render bias report PDF: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to render bias report PDF")

    fname = f"bias_report_{dataset_id}_{report.dataset_version}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'{_disposition(download)}; filename="{fname}"'},
    )


@router.get("/{user_id}/{dataset_id}/html", response_class=HTMLResponse)
async def get_bias_report_html(
    user_id: str,
    dataset_id: str,
    version: Optional[str] = Query(None, description="Dataset version of the bias report (default: latest)"),
    include_transformation: bool = Query(True, description="Merge the transformation report when one can be resolved"),
    include_model_bias: bool = Query(False, description="Append the latest model bias audit trained on this dataset"),
    tz: Optional[str] = Query(None, description="IANA timezone for displayed timestamps (default: REPORT_TIMEZONE)"),
    download: bool = Query(False, description="true = download attachment; false = inline"),
):
    """Same bias report as the PDF, as HTML that stacks on a phone screen."""
    report, bias_doc, transformation_doc, model_doc, config = await _dataset_report_inputs(
        user_id, dataset_id, version, include_transformation, include_model_bias, tz
    )
    try:
        html = await anyio.to_thread.run_sync(
            lambda: build_report_html(bias_doc, transformation_doc, config=config, model_bias=model_doc)
        )
    except Exception as e:
        logger.error(f"Failed to render bias report HTML: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to render bias report HTML")

    fname = f"bias_report_{dataset_id}_{report.dataset_version}.html"
    return HTMLResponse(
        content=html,
        headers={"Content-Disposition": f'{_disposition(download)}; filename="{fname}"'},
    )


@router.get("/{user_id}/{dataset_id}", response_model=BiasReportResponse)
async def get_bias_report(
    user_id: str, 
    dataset_id: str,
    version: Optional[str] = Query(None, description="Dataset version (defaults to latest)")
):
    """Get bias report for a dataset (specific version or latest)"""
    report = await bias_report_service.get_report(user_id, dataset_id, version)
    if not report:
        raise _bias_not_found(dataset_id, version)
    return report


@router.get("/{user_id}/{dataset_id}/all", response_model=list[BiasReportResponse])
async def get_all_bias_reports(user_id: str, dataset_id: str):
    """Get all bias reports for a dataset (all versions)"""
    reports = await bias_report_service.get_all_reports(user_id, dataset_id)
    return reports


@router.delete("/{user_id}/{dataset_id}")
async def delete_bias_report(
    user_id: str, 
    dataset_id: str,
    version: Optional[str] = Query(None, description="Dataset version (deletes all versions if not specified)")
):
    """Delete bias report(s) for a dataset"""
    deleted = await bias_report_service.delete_report(user_id, dataset_id, version)
    if not deleted:
        version_msg = f" version {version}" if version else "s"
        raise HTTPException(status_code=404, detail=f"Bias report{version_msg} not found")
    
    version_msg = f" for version {version}" if version else "s"
    return {"message": f"Bias report{version_msg} deleted successfully"}
