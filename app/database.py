"""SQLite persistence helpers for Android App Doctor diagnostic report history.

Stores only structured detected error metadata, summaries, and optional AI
diagnoses — never raw logcat contents, API keys, or secrets. All SQL queries
use parameterized placeholders.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sqlite3
from typing import Iterator, Literal, Optional

from app.config import settings
from app.schemas import (
    LogAnalysisResponse,
    ReportDetailResponse,
    ReportListResponse,
    ReportSummaryItem,
    SavedAiDiagnosis,
    SavedErrorRecord,
)

logger = logging.getLogger(__name__)

SeverityFilter = Literal["all", "critical", "high", "medium", "none"]

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS diagnostic_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('paste', 'upload')),
    filename TEXT,
    total_lines INTEGER NOT NULL DEFAULT 0,
    total_errors INTEGER NOT NULL DEFAULT 0,
    critical_count INTEGER NOT NULL DEFAULT 0,
    high_count INTEGER NOT NULL DEFAULT 0,
    medium_count INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL,
    errors_json TEXT NOT NULL,
    ai_diagnosis_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_diagnostic_reports_created_at
    ON diagnostic_reports (created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_diagnostic_reports_severity
    ON diagnostic_reports (critical_count, high_count, medium_count);
"""


class DatabaseError(RuntimeError):
    """Raised when a SQLite operation fails safely."""


def _resolve_db_path() -> Path:
    """Resolve the active SQLite path dynamically (supports test overrides)."""
    return Path(settings.database_path)


def _escape_like(value: str) -> str:
    """Escape SQLite LIKE wildcards so search text is treated literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _ensure_migrations(conn: sqlite3.Connection) -> None:
    """Safely migrate existing Phase 2 databases to include ai_diagnosis_json."""
    columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(diagnostic_reports)").fetchall()
    }
    if "ai_diagnosis_json" not in columns:
        conn.execute("ALTER TABLE diagnostic_reports ADD COLUMN ai_diagnosis_json TEXT")


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    """Open a configured SQLite connection, ensuring directory, schema, and migrations."""
    db_path = _resolve_db_path()
    conn: Optional[sqlite3.Connection] = None
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.executescript(_SCHEMA_SQL)
        _ensure_migrations(conn)
        yield conn
        conn.commit()
    except sqlite3.Error as exc:
        if conn is not None:
            conn.rollback()
        logger.exception("SQLite database error at %s", db_path)
        raise DatabaseError("Database operation failed.") from exc
    except OSError as exc:
        logger.exception("Could not access database directory for %s", db_path)
        raise DatabaseError("Database storage is unavailable.") from exc
    finally:
        if conn is not None:
            conn.close()


def init_db() -> None:
    """Ensure the data directory, SQLite database file, table, and indexes exist."""
    with _connect():
        pass


def save_report(analysis: LogAnalysisResponse) -> int:
    """Persist a completed diagnostic analysis without raw log contents.

    Returns the newly created integer report ID.
    """
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Store structured error information only — explicitly exclude raw context_lines.
    structured_errors = [
        SavedErrorRecord(
            id=err.id,
            error_type=err.error_type,
            severity=err.severity,
            line_number=err.line_number,
            timestamp=err.timestamp,
            tag=err.tag,
            message=err.message,
            exception_class=err.exception_class,
            process_name=err.process_name,
            location=err.location,
            stack_trace=err.stack_trace,
        ).model_dump()
        for err in analysis.errors
    ]
    errors_json = json.dumps(structured_errors, ensure_ascii=False)

    with _connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO diagnostic_reports (
                created_at,
                source,
                filename,
                total_lines,
                total_errors,
                critical_count,
                high_count,
                medium_count,
                summary,
                errors_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                created_at,
                analysis.source,
                analysis.filename,
                analysis.summary.total_lines,
                analysis.summary.total_errors,
                analysis.summary.critical_count,
                analysis.summary.high_count,
                analysis.summary.medium_count,
                analysis.message,
                errors_json,
            ),
        )
        return int(cursor.lastrowid)


def save_ai_diagnosis(report_id: int, diagnosis: SavedAiDiagnosis) -> bool:
    """Save or replace the AI diagnosis JSON for an existing report."""
    diagnosis_json = json.dumps(diagnosis.model_dump(), ensure_ascii=False)
    with _connect() as conn:
        cursor = conn.execute(
            """
            UPDATE diagnostic_reports
            SET ai_diagnosis_json = ?
            WHERE id = ?
            """,
            (diagnosis_json, report_id),
        )
        return cursor.rowcount > 0


def list_reports(
    limit: int = 10,
    offset: int = 0,
    search: Optional[str] = None,
    severity: SeverityFilter = "all",
) -> ReportListResponse:
    """Return paginated diagnostic reports ordered newest first."""
    where_clauses: list[str] = []
    params: list[object] = []

    if severity == "critical":
        where_clauses.append("critical_count > 0")
    elif severity == "high":
        where_clauses.append("high_count > 0")
    elif severity == "medium":
        where_clauses.append("medium_count > 0")
    elif severity == "none":
        where_clauses.append("total_errors = 0")

    cleaned_search = (search or "").strip()
    if cleaned_search:
        like_pattern = f"%{_escape_like(cleaned_search)}%"
        where_clauses.append(
            "("
            "COALESCE(filename, '') LIKE ? ESCAPE '\\' OR "
            "summary LIKE ? ESCAPE '\\' OR "
            "source LIKE ? ESCAPE '\\' OR "
            "errors_json LIKE ? ESCAPE '\\' OR "
            "CAST(id AS TEXT) = ?"
            ")"
        )
        params.extend([like_pattern, like_pattern, like_pattern, like_pattern, cleaned_search])

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    with _connect() as conn:
        total_saved_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM diagnostic_reports"
        ).fetchone()
        total_saved = int(total_saved_row["cnt"]) if total_saved_row else 0

        total_row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM diagnostic_reports {where_sql}",
            tuple(params),
        ).fetchone()
        total_matching = int(total_row["cnt"]) if total_row else 0

        rows = conn.execute(
            f"""
            SELECT
                id,
                created_at,
                source,
                filename,
                total_lines,
                total_errors,
                critical_count,
                high_count,
                medium_count,
                summary,
                (ai_diagnosis_json IS NOT NULL AND ai_diagnosis_json != '') AS has_ai_diagnosis
            FROM diagnostic_reports
            {where_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            tuple(params) + (limit, offset),
        ).fetchall()

    items = [
        ReportSummaryItem(
            id=row["id"],
            created_at=row["created_at"],
            source=row["source"],
            filename=row["filename"],
            total_lines=row["total_lines"],
            total_errors=row["total_errors"],
            critical_count=row["critical_count"],
            high_count=row["high_count"],
            medium_count=row["medium_count"],
            summary=row["summary"],
            has_ai_diagnosis=bool(row["has_ai_diagnosis"]),
        )
        for row in rows
    ]

    return ReportListResponse(
        items=items,
        total=total_matching,
        total_saved=total_saved,
        limit=limit,
        offset=offset,
    )


def get_report(report_id: int) -> Optional[ReportDetailResponse]:
    """Fetch a single diagnostic report by ID, or None if it does not exist."""
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT
                id,
                created_at,
                source,
                filename,
                total_lines,
                total_errors,
                critical_count,
                high_count,
                medium_count,
                summary,
                errors_json,
                ai_diagnosis_json
            FROM diagnostic_reports
            WHERE id = ?
            """,
            (report_id,),
        ).fetchone()

    if row is None:
        return None

    try:
        parsed_errors = json.loads(row["errors_json"])
        if not isinstance(parsed_errors, list):
            parsed_errors = []
    except (TypeError, json.JSONDecodeError):
        logger.warning("Corrupted errors_json encountered for report #%s", report_id)
        parsed_errors = []

    errors = [SavedErrorRecord(**item) for item in parsed_errors if isinstance(item, dict)]

    ai_diagnosis: Optional[SavedAiDiagnosis] = None
    raw_ai = row["ai_diagnosis_json"]
    if raw_ai:
        try:
            ai_diagnosis = SavedAiDiagnosis.model_validate_json(raw_ai)
        except Exception:
            logger.warning("Corrupted ai_diagnosis_json encountered for report #%s", report_id)
            ai_diagnosis = None

    return ReportDetailResponse(
        id=row["id"],
        created_at=row["created_at"],
        source=row["source"],
        filename=row["filename"],
        total_lines=row["total_lines"],
        total_errors=row["total_errors"],
        critical_count=row["critical_count"],
        high_count=row["high_count"],
        medium_count=row["medium_count"],
        summary=row["summary"],
        errors=errors,
        ai_diagnosis=ai_diagnosis,
    )


def delete_report(report_id: int) -> bool:
    """Delete a single report by ID. Returns True if a row was deleted."""
    with _connect() as conn:
        cursor = conn.execute(
            "DELETE FROM diagnostic_reports WHERE id = ?",
            (report_id,),
        )
        return cursor.rowcount > 0
