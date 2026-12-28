"""Pydantic models for API requests and responses."""

from typing import Literal, Optional

from pydantic import BaseModel, Field


class AdbStatus(BaseModel):
    """Read-only status of the local ADB executable."""

    available: bool
    executable: str
    resolved_path: Optional[str] = None
    version: Optional[str] = None
    message: str


class HealthResponse(BaseModel):
    """Response model for GET /api/health."""

    status: str
    app_name: str
    version: str
    stage: str
    mode: str
    adb: AdbStatus
    gemini_configured: bool
    database_path: str


class LogAnalysisRequest(BaseModel):
    """Request body for POST /api/logs/analyze."""

    log_text: str = Field(..., description="Raw Android logcat text pasted by the user.")


class DetectedError(BaseModel):
    """A single detected Android error or crash signature."""

    id: int
    error_type: str
    severity: Literal["critical", "high", "medium"]
    line_number: int
    timestamp: Optional[str] = None
    tag: Optional[str] = None
    message: str
    exception_class: Optional[str] = None
    process_name: Optional[str] = None
    location: Optional[str] = None
    stack_trace: list[str] = Field(default_factory=list)
    context_lines: list[str] = Field(default_factory=list)


class SavedErrorRecord(BaseModel):
    """Structured detected error stored in SQLite (raw context_lines omitted)."""

    id: int
    error_type: str
    severity: Literal["critical", "high", "medium"]
    line_number: int
    timestamp: Optional[str] = None
    tag: Optional[str] = None
    message: str
    exception_class: Optional[str] = None
    process_name: Optional[str] = None
    location: Optional[str] = None
    stack_trace: list[str] = Field(default_factory=list)


class ErrorDiagnosisItem(BaseModel):
    """Structured Gemini AI explanation for one detected error."""

    error_id: int
    error_type: str
    plain_english_explanation: str
    likely_root_cause: str
    severity: Literal["critical", "high", "medium", "low"]
    severity_explanation: str
    confidence: Literal["high", "medium", "low"]
    confidence_explanation: str
    suggested_fixes: list[str] = Field(default_factory=list)
    prevention_tips: list[str] = Field(default_factory=list)


class AiDiagnosisPayload(BaseModel):
    """JSON schema expected from Gemini for a diagnostic report."""

    overall_summary: str
    diagnoses: list[ErrorDiagnosisItem] = Field(default_factory=list)


class SavedAiDiagnosis(BaseModel):
    """Persisted AI diagnosis linked to a diagnostic report."""

    model: str
    generated_at: str
    overall_summary: str
    diagnoses: list[ErrorDiagnosisItem] = Field(default_factory=list)
    redacted_items_count: int = 0
    analyzed_error_count: int = 0
    truncated_errors: bool = False


class AiDiagnosisResponse(BaseModel):
    """Response model for POST /api/reports/{report_id}/diagnose."""

    report_id: int
    diagnosis: SavedAiDiagnosis
    message: str


class LogSummary(BaseModel):
    """Aggregate statistics for an analysed logcat input."""

    total_lines: int
    non_empty_lines: int
    total_errors: int
    critical_count: int
    high_count: int
    medium_count: int
    counts_by_type: dict[str, int] = Field(default_factory=dict)
    has_errors: bool
    truncated: bool = False


class LogAnalysisResponse(BaseModel):
    """Response model for logcat paste/upload analysis endpoints."""

    source: Literal["paste", "upload"]
    filename: Optional[str] = None
    summary: LogSummary
    errors: list[DetectedError] = Field(default_factory=list)
    message: str
    report_id: Optional[int] = None


class ReportSummaryItem(BaseModel):
    """Compact diagnostic report row for history listing."""

    id: int
    created_at: str
    source: Literal["paste", "upload"]
    filename: Optional[str] = None
    total_lines: int
    total_errors: int
    critical_count: int
    high_count: int
    medium_count: int
    summary: str
    has_ai_diagnosis: bool = False


class ReportListResponse(BaseModel):
    """Paginated response for GET /api/reports."""

    items: list[ReportSummaryItem] = Field(default_factory=list)
    total: int
    total_saved: int
    limit: int
    offset: int


class ReportDetailResponse(BaseModel):
    """Full saved diagnostic report (no raw logcat contents stored)."""

    id: int
    created_at: str
    source: Literal["paste", "upload"]
    filename: Optional[str] = None
    total_lines: int
    total_errors: int
    critical_count: int
    high_count: int
    medium_count: int
    summary: str
    errors: list[SavedErrorRecord] = Field(default_factory=list)
    ai_diagnosis: Optional[SavedAiDiagnosis] = None


class ReportDeleteResponse(BaseModel):
    """Response model for DELETE /api/reports/{report_id}."""

    deleted: bool
    report_id: int
    message: str
