"""FastAPI entry point for Android App Doctor (Phase 2)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
import re
from typing import Literal, Optional

from fastapi import FastAPI, File, HTTPException, Path as PathParam, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app.adb_service import check_adb_status
from app.ai_doctor import AiDiagnosisError, diagnose_report_with_gemini
from app.config import BASE_DIR, DATA_DIR, STATIC_DIR, settings
from app.database import (
    DatabaseError,
    delete_report,
    get_report,
    init_db,
    list_reports,
    save_ai_diagnosis,
    save_report,
)
from app.log_parser import analyze_logcat_text
from app.schemas import (
    AiDiagnosisResponse,
    HealthResponse,
    LogAnalysisRequest,
    LogAnalysisResponse,
    ReportDeleteResponse,
    ReportDetailResponse,
    ReportListResponse,
)

logger = logging.getLogger(__name__)

# Ensure local data directory exists for SQLite storage.
DATA_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_UPLOAD_CONTENT_TYPES = {
    "",
    "text/plain",
    "text/x-log",
    "application/x-log",
    "application/octet-stream",
}

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_BINARY_CONTROL_RATIO = 0.10


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize SQLite storage on application startup."""
    try:
        init_db()
    except DatabaseError:
        logger.exception("Failed to initialize SQLite database during startup.")
    yield


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="AI-powered, strictly read-only Android application diagnostic assistant.",
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _sanitize_filename(raw_filename: str | None) -> str:
    """Strip directory components and control characters from an uploaded filename."""
    cleaned = _CONTROL_CHARS_RE.sub("", Path(raw_filename or "").name).strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="Uploaded file must have a valid filename.")

    if not cleaned.lower().endswith(".txt"):
        raise HTTPException(
            status_code=400,
            detail="Only plain text (.txt) logcat files are allowed.",
        )

    # Reject bare ".txt" with no filename stem (Path(".txt").suffix is "").
    path_obj = Path(cleaned)
    if path_obj.suffix.lower() != ".txt" or not path_obj.stem.strip():
        raise HTTPException(
            status_code=400,
            detail="Only plain text (.txt) logcat files with a valid filename are allowed.",
        )

    return cleaned


def _has_excessive_control_chars(text: str) -> bool:
    """Detect disguised binary content by checking non-printable control character ratio."""
    sample = text[:8192]
    if not sample:
        return False

    control_count = sum(
        1 for ch in sample if ord(ch) < 32 and ch not in ("\t", "\r", "\n")
    )
    return (control_count / len(sample)) > _MAX_BINARY_CONTROL_RATIO


def _decode_log_bytes(raw_bytes: bytes) -> str:
    """Decode plain-text logcat bytes safely (UTF-8, UTF-8 BOM, or UTF-16 BOM).

    Rejects binary files that contain null bytes without a UTF-16 BOM or excessive
    non-printable control characters.
    """
    if not raw_bytes:
        raise HTTPException(
            status_code=400,
            detail="The uploaded .txt file is empty.",
        )

    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        text = raw_bytes.decode("utf-8-sig", errors="replace")
    elif raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        # Common on Windows when saving logs with PowerShell redirection (`>`).
        try:
            text = raw_bytes.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise HTTPException(
                status_code=400,
                detail="Could not decode the UTF-16 text file. Please re-save it as UTF-8 .txt.",
            ) from exc
    else:
        if b"\x00" in raw_bytes:
            raise HTTPException(
                status_code=400,
                detail="Uploaded file appears to contain binary data, not plain text logcat.",
            )
        text = raw_bytes.decode("utf-8", errors="replace")

    if "\x00" in text or _has_excessive_control_chars(text):
        raise HTTPException(
            status_code=400,
            detail="Uploaded file appears to contain binary data, not plain text logcat.",
        )

    return text


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    """Serve the single-page dashboard."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health", response_model=HealthResponse, tags=["System"])
def health_check() -> HealthResponse:
    """Return backend, ADB, and Gemini configuration status."""
    settings.refresh_env()
    adb_status = check_adb_status()
    try:
        db_display_path = str(settings.database_path.resolve().relative_to(BASE_DIR.resolve()))
    except ValueError:
        db_display_path = str(settings.database_path)

    return HealthResponse(
        status="ok",
        app_name=settings.app_name,
        version=settings.app_version,
        stage=settings.stage,
        mode="read_only",
        adb=adb_status,
        gemini_configured=settings.gemini_configured,
        database_path=db_display_path,
    )


@app.post("/api/logs/analyze", response_model=LogAnalysisResponse, tags=["Log Demo Mode"])
def analyze_pasted_logs(payload: LogAnalysisRequest) -> LogAnalysisResponse:
    """Analyse pasted Android logcat text locally and save its structured report."""
    raw_bytes = payload.log_text.encode("utf-8")
    if len(raw_bytes) > settings.max_log_bytes:
        max_mb = settings.max_log_bytes // (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"Log text exceeds the {max_mb} MB limit. Please paste a smaller excerpt.",
        )

    if "\x00" in payload.log_text or _has_excessive_control_chars(payload.log_text):
        raise HTTPException(
            status_code=400,
            detail="Pasted input contains invalid binary or control characters.",
        )

    if not payload.log_text.strip():
        raise HTTPException(
            status_code=400,
            detail="Please paste Android logcat text before clicking Analyse Logs.",
        )

    try:
        analysis = analyze_logcat_text(log_text=payload.log_text, source="paste")
    except Exception as exc:
        logger.exception("Unexpected error while analysing pasted logcat text.")
        raise HTTPException(
            status_code=500,
            detail="Unexpected server error while analysing pasted logs. Check the server terminal.",
        ) from exc

    try:
        analysis.report_id = save_report(analysis)
    except DatabaseError as exc:
        logger.warning("Could not persist pasted-log report: %s", exc)
        raise HTTPException(
            status_code=500,
            detail="Log analysis completed, but saving the report to SQLite failed.",
        ) from exc

    return analysis


@app.post("/api/logs/upload", response_model=LogAnalysisResponse, tags=["Log Demo Mode"])
async def analyze_uploaded_log_file(
    file: UploadFile = File(...),
) -> LogAnalysisResponse:
    """Safely read and analyse an uploaded .txt logcat file and save its report."""
    safe_name = _sanitize_filename(file.filename)

    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if content_type not in ALLOWED_UPLOAD_CONTENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file content type '{content_type}'. Please upload a .txt file.",
        )

    try:
        # Read at most max_log_bytes + 1 so oversized uploads cannot exhaust memory.
        raw_bytes = await file.read(settings.max_log_bytes + 1)
    except Exception as exc:
        logger.exception("Failed to read uploaded file '%s'.", safe_name)
        raise HTTPException(
            status_code=500,
            detail="Failed to read the uploaded file on the server. Please try uploading it again.",
        ) from exc
    finally:
        await file.close()

    if len(raw_bytes) > settings.max_log_bytes:
        max_mb = settings.max_log_bytes // (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"Uploaded file exceeds the {max_mb} MB limit.",
        )

    log_text = _decode_log_bytes(raw_bytes)
    if not log_text.strip():
        raise HTTPException(
            status_code=400,
            detail="The uploaded .txt file is empty.",
        )

    try:
        analysis = analyze_logcat_text(log_text=log_text, source="upload", filename=safe_name)
    except Exception as exc:
        logger.exception("Unexpected error while analysing uploaded file '%s'.", safe_name)
        raise HTTPException(
            status_code=500,
            detail="Unexpected server error while analysing the uploaded file. Check the server terminal.",
        ) from exc

    try:
        analysis.report_id = save_report(analysis)
    except DatabaseError as exc:
        logger.warning("Could not persist uploaded-file report: %s", exc)
        raise HTTPException(
            status_code=500,
            detail="Log analysis completed, but saving the report to SQLite failed.",
        ) from exc

    return analysis


@app.get("/api/reports", response_model=ReportListResponse, tags=["Report History"])
def api_list_reports(
    limit: int = Query(10, ge=1, le=100, description="Maximum reports to return."),
    offset: int = Query(0, ge=0, description="Number of reports to skip."),
    search: Optional[str] = Query(
        None,
        max_length=200,
        description="Filter by filename, source, summary, error text, or report ID.",
    ),
    severity: Literal["all", "critical", "high", "medium", "none"] = Query(
        "all",
        description="Filter reports containing errors of this severity.",
    ),
) -> ReportListResponse:
    """List saved diagnostic reports ordered newest first."""
    try:
        return list_reports(limit=limit, offset=offset, search=search, severity=severity)
    except DatabaseError as exc:
        raise HTTPException(
            status_code=500,
            detail="Could not load report history from SQLite.",
        ) from exc


@app.get(
    "/api/reports/{report_id}",
    response_model=ReportDetailResponse,
    tags=["Report History"],
)
def api_get_report(
    report_id: int = PathParam(..., ge=1, description="Positive integer report ID."),
) -> ReportDetailResponse:
    """Return a single saved diagnostic report by ID."""
    try:
        report = get_report(report_id)
    except DatabaseError as exc:
        raise HTTPException(
            status_code=500,
            detail="Could not retrieve the diagnostic report from SQLite.",
        ) from exc

    if report is None:
        raise HTTPException(status_code=404, detail=f"Diagnostic report #{report_id} not found.")
    return report


@app.delete(
    "/api/reports/{report_id}",
    response_model=ReportDeleteResponse,
    tags=["Report History"],
)
def api_delete_report(
    report_id: int = PathParam(..., ge=1, description="Positive integer report ID."),
) -> ReportDeleteResponse:
    """Delete an individual saved diagnostic report."""
    try:
        deleted = delete_report(report_id)
    except DatabaseError as exc:
        raise HTTPException(
            status_code=500,
            detail="Could not delete the diagnostic report from SQLite.",
        ) from exc

    if not deleted:
        raise HTTPException(status_code=404, detail=f"Diagnostic report #{report_id} not found.")

    return ReportDeleteResponse(
        deleted=True,
        report_id=report_id,
        message=f"Diagnostic report #{report_id} deleted successfully.",
    )


@app.get("/api/reports/{report_id}/export", tags=["Report History"])
def api_export_report(
    report_id: int = PathParam(..., ge=1, description="Positive integer report ID."),
) -> Response:
    """Export a single diagnostic report as a downloadable JSON file."""
    try:
        report = get_report(report_id)
    except DatabaseError as exc:
        raise HTTPException(
            status_code=500,
            detail="Could not export the diagnostic report from SQLite.",
        ) from exc

    if report is None:
        raise HTTPException(status_code=404, detail=f"Diagnostic report #{report_id} not found.")

    export_payload = json.dumps(report.model_dump(), indent=2, ensure_ascii=False)
    download_name = f"android-app-doctor-report-{report.id}.json"

    return Response(
        content=export_payload,
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{download_name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.post(
    "/api/reports/{report_id}/diagnose",
    response_model=AiDiagnosisResponse,
    tags=["AI Diagnosis"],
)
def api_diagnose_report(
    report_id: int = PathParam(..., ge=1, description="Positive integer report ID."),
) -> AiDiagnosisResponse:
    """Explicitly run Gemini AI diagnosis on a saved report's redacted error summaries.

    Never triggered automatically during log analysis. Saves the resulting diagnosis
    in SQLite linked to this report and allows re-running diagnosis on demand.
    """
    try:
        report = get_report(report_id)
    except DatabaseError as exc:
        raise HTTPException(
            status_code=500,
            detail="Could not load the diagnostic report from SQLite.",
        ) from exc

    if report is None:
        raise HTTPException(status_code=404, detail=f"Diagnostic report #{report_id} not found.")

    try:
        diagnosis = diagnose_report_with_gemini(report)
    except AiDiagnosisError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    try:
        saved = save_ai_diagnosis(report_id, diagnosis)
    except DatabaseError as exc:
        logger.warning("Could not save AI diagnosis for report #%s: %s", report_id, exc)
        raise HTTPException(
            status_code=500,
            detail="AI diagnosis completed, but saving the result to SQLite failed.",
        ) from exc

    if not saved:
        raise HTTPException(status_code=404, detail=f"Diagnostic report #{report_id} not found.")

    return AiDiagnosisResponse(
        report_id=report_id,
        diagnosis=diagnosis,
        message=f"AI diagnosis generated and saved for Report #{report_id}.",
    )
