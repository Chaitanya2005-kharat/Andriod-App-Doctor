"""Local Android logcat parser and automatic error detector.

Runs completely locally without ADB, Gemini API calls, or device access.
"""

from collections import Counter
from dataclasses import dataclass
import re
from typing import Literal, Optional

from app.config import settings
from app.schemas import DetectedError, LogAnalysisResponse, LogSummary

Severity = Literal["critical", "high", "medium"]

# Common logcat header formats:
# 1) threadtime: 12-20 12:15:30.123  1234  5678 E AndroidRuntime: message
_THREADTIME_RE = re.compile(
    r"^(?P<timestamp>\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\s+"
    r"(?P<pid>\d+)\s+(?P<tid>\d+)\s+(?P<level>[VDIWEFA])\s+"
    r"(?P<tag>[^:]+?)\s*:\s?(?P<message>.*)$"
)
# 2) time: 12-20 12:15:30.123 E/AndroidRuntime( 1234): message
_TIME_RE = re.compile(
    r"^(?P<timestamp>\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\s+"
    r"(?P<level>[VDIWEFA])/(?P<tag>[^(]+?)\(\s*(?P<pid>\d+)\):\s?(?P<message>.*)$"
)
# 3) brief: E/AndroidRuntime( 1234): message
_BRIEF_RE = re.compile(
    r"^(?P<level>[VDIWEFA])/(?P<tag>[^(]+?)\(\s*(?P<pid>\d+)\):\s?(?P<message>.*)$"
)

# Continuation lines commonly attached to Java/Kotlin stack traces or ANR dumps.
_CONTINUATION_RE = re.compile(
    r"^(?:\s*at\s+|\s*Caused by:|\s*Suppressed:|\s*\.\.\.\s+\d+\s+more\b|"
    r"Process:\s|PID:\s|Cmd line:\s|Reason:\s|Build fingerprint:\s|"
    r"Activity:\s|Subject:\s|Parent:\s|Load:\s|CPU usage)"
)

_STACK_FRAME_RE = re.compile(
    r"^\s*at\s+(?P<symbol>[A-Za-z0-9_.$<>]+)\((?P<file>[^):]+?)(?::(?P<line>\d+))?\)"
)
_CAUSED_BY_RE = re.compile(r"^\s*(?:Caused by|Suppressed):\s*(.+)")
_MORE_FRAMES_RE = re.compile(r"^\s*\.\.\.\s+\d+\s+more\b")
_EXCEPTION_CLASS_RE = re.compile(
    r"\b((?:[a-zA-Z_][a-zA-Z0-9_]*\.)+[A-Z][a-zA-Z0-9_$]*(?:Exception|Error)|"
    r"(?:NullPointerException|IllegalStateException|OutOfMemoryError|SecurityException|RuntimeException))\b"
)
_PROCESS_LINE_RE = re.compile(r"\bProcess:\s*([A-Za-z0-9_.:-]+)")
_ANR_PROCESS_RE = re.compile(r"\bANR in\s+([A-Za-z0-9_.:-]+)", re.IGNORECASE)
_FRAMEWORK_PREFIXES = (
    "android.",
    "androidx.",
    "java.",
    "javax.",
    "kotlin.",
    "kotlinx.",
    "dalvik.",
    "sun.",
    "com.android.",
    "org.json.",
)


@dataclass(frozen=True)
class ErrorRule:
    """Regex rule mapping a logcat signature to an error type and severity."""

    error_type: str
    severity: Severity
    pattern: re.Pattern[str]


@dataclass
class ParsedLine:
    """Structured representation of a single logcat line."""

    line_number: int
    raw: str
    timestamp: Optional[str]
    level: Optional[str]
    tag: Optional[str]
    message: str


# Specific error rules checked first so crashes/exceptions get exact labels.
_SPECIFIC_RULES: tuple[ErrorRule, ...] = (
    ErrorRule(
        error_type="FATAL EXCEPTION",
        severity="critical",
        pattern=re.compile(r"\bFATAL EXCEPTION\b", re.IGNORECASE),
    ),
    ErrorRule(
        error_type="OutOfMemoryError",
        severity="critical",
        pattern=re.compile(r"\b(?:[a-zA-Z0-9_.]+\.)?OutOfMemoryError\b"),
    ),
    ErrorRule(
        error_type="ANR",
        severity="critical",
        pattern=re.compile(
            r"\bANR in\b|\bApplication Not Responding\b|\bInput dispatching timed out\b",
            re.IGNORECASE,
        ),
    ),
    ErrorRule(
        error_type="NullPointerException",
        severity="high",
        pattern=re.compile(r"\b(?:[a-zA-Z0-9_.]+\.)?NullPointerException\b"),
    ),
    ErrorRule(
        error_type="IllegalStateException",
        severity="high",
        pattern=re.compile(r"\b(?:[a-zA-Z0-9_.]+\.)?IllegalStateException\b"),
    ),
    ErrorRule(
        error_type="SecurityException",
        severity="high",
        pattern=re.compile(r"\b(?:[a-zA-Z0-9_.]+\.)?SecurityException\b"),
    ),
)

_ANDROID_RUNTIME_MENTION_RE = re.compile(r"\bAndroidRuntime\b", re.IGNORECASE)
_RUNTIME_ERROR_HINT_RE = re.compile(
    r"\b(?:error|exception|crash|shutting down vm|failed|fatal|caused by)\b",
    re.IGNORECASE,
)
_IGNORED_RUNTIME_DETAIL_RE = re.compile(
    r"^(?:at\s+|\.\.\.\s+\d+\s+more\b|Process:\s|PID:\s|------\s)",
    re.IGNORECASE,
)

# Bounds keep error cards concise and prevent huge stack traces from bloating responses.
_MAX_CONTEXT_LINES = 10
_MAX_STACK_TRACE_LINES = 12
_MAX_METADATA_LOOKAHEAD = 15


def _parse_line(line_number: int, raw: str) -> ParsedLine:
    """Extract timestamp, level, tag, and message when a known logcat format matches."""
    stripped = raw.rstrip("\r\n")

    for regex in (_THREADTIME_RE, _TIME_RE, _BRIEF_RE):
        match = regex.match(stripped)
        if match:
            groups = match.groupdict()
            return ParsedLine(
                line_number=line_number,
                raw=stripped,
                timestamp=groups.get("timestamp"),
                level=groups.get("level"),
                tag=(groups.get("tag") or "").strip() or None,
                message=(groups.get("message") or "").strip(),
            )

    return ParsedLine(
        line_number=line_number,
        raw=stripped,
        timestamp=None,
        level=None,
        tag=None,
        message=stripped.strip(),
    )


def _format_frame_location(file_name: str, line_no: Optional[str]) -> str:
    """Format a source file and optional line number cleanly."""
    clean_file = file_name.strip()
    if line_no:
        return f"{clean_file}:{line_no}"
    return clean_file


def _is_stack_trace_line(message: str) -> bool:
    """Return True for stack frame, Caused by, Suppressed, or '... N more' lines."""
    return bool(
        _STACK_FRAME_RE.match(message)
        or _CAUSED_BY_RE.match(message)
        or _MORE_FRAMES_RE.match(message)
    )


def _extract_context(
    parsed_lines: list[ParsedLine],
    start_index: int,
    max_lines: int = _MAX_CONTEXT_LINES,
) -> list[str]:
    """Collect the matched line and immediately related continuation lines."""
    origin = parsed_lines[start_index]
    context = [origin.raw]

    for offset in range(1, max_lines + 1):
        idx = start_index + offset
        if idx >= len(parsed_lines):
            break

        candidate = parsed_lines[idx]
        if not candidate.raw.strip():
            break

        # Keep stack traces, Caused by, Process/PID, and ANR metadata lines.
        if _CONTINUATION_RE.match(candidate.message):
            context.append(candidate.raw)
            continue

        # Also keep immediate same-tag lines for AndroidRuntime / ActivityManager blocks.
        if (
            origin.tag
            and candidate.tag == origin.tag
            and candidate.level in ("E", "F", "W")
            and not any(rule.pattern.search(candidate.message) for rule in _SPECIFIC_RULES)
        ):
            context.append(candidate.raw)
            continue

        break

    return context


def _extract_error_metadata(
    parsed_lines: list[ParsedLine],
    start_index: int,
) -> tuple[Optional[str], Optional[str], Optional[str], list[str]]:
    """Extract exception class, process name, best source location, and stack trace lines."""
    origin = parsed_lines[start_index]
    exception_class: Optional[str] = None
    process_name: Optional[str] = None
    first_frame_location: Optional[str] = None
    app_frame_location: Optional[str] = None
    stack_trace: list[str] = []

    exc_match = _EXCEPTION_CLASS_RE.search(origin.message)
    if exc_match:
        exception_class = exc_match.group(1)

    anr_match = _ANR_PROCESS_RE.search(origin.message)
    if anr_match:
        process_name = anr_match.group(1)
    else:
        proc_match = _PROCESS_LINE_RE.search(origin.message)
        if proc_match:
            process_name = proc_match.group(1)

    for offset in range(1, _MAX_METADATA_LOOKAHEAD + 1):
        idx = start_index + offset
        if idx >= len(parsed_lines):
            break

        candidate = parsed_lines[idx]
        msg = candidate.message.strip()
        if not msg:
            break

        # Stop once we leave the same crash/log block.
        same_tag = origin.tag is None or candidate.tag is None or candidate.tag == origin.tag
        if not same_tag and not _CONTINUATION_RE.match(candidate.message):
            break

        # Stop if a different FATAL EXCEPTION / ANR block begins.
        if re.search(r"\b(?:FATAL EXCEPTION|ANR in)\b", msg, re.IGNORECASE):
            break

        if not process_name:
            proc_match = _PROCESS_LINE_RE.search(msg)
            if proc_match:
                process_name = proc_match.group(1)

        if not exception_class:
            exc_match = _EXCEPTION_CLASS_RE.search(msg)
            if exc_match:
                exception_class = exc_match.group(1)

        if _is_stack_trace_line(candidate.message):
            if len(stack_trace) < _MAX_STACK_TRACE_LINES:
                stack_trace.append(msg)

            frame_match = _STACK_FRAME_RE.match(candidate.message)
            if frame_match:
                symbol = frame_match.group("symbol")
                loc = _format_frame_location(
                    frame_match.group("file"),
                    frame_match.group("line"),
                )
                if first_frame_location is None:
                    first_frame_location = f"{symbol} ({loc})"
                if app_frame_location is None and not symbol.startswith(_FRAMEWORK_PREFIXES):
                    app_frame_location = f"{symbol} ({loc})"

        elif not _CONTINUATION_RE.match(candidate.message) and not (
            origin.tag and candidate.tag == origin.tag and candidate.level in ("E", "F", "W")
        ):
            break

    location = app_frame_location or first_frame_location
    return exception_class, process_name, location, stack_trace


def _is_android_runtime_error(parsed: ParsedLine) -> bool:
    """Detect AndroidRuntime errors while avoiding noisy stack-frame duplicates."""
    has_runtime_tag = bool(parsed.tag and parsed.tag.lower() == "androidruntime")
    has_runtime_text = bool(_ANDROID_RUNTIME_MENTION_RE.search(parsed.message))

    if not (has_runtime_tag or has_runtime_text):
        return False

    # Skip pure continuation frames like `at com.example...` or `Process: ...`.
    if _IGNORED_RUNTIME_DETAIL_RE.match(parsed.message.strip()):
        return False

    # Flag if log level is error/fatal or message explicitly describes an error.
    if parsed.level in ("E", "F"):
        return True

    return bool(_RUNTIME_ERROR_HINT_RE.search(parsed.message))


def _runtime_severity(parsed: ParsedLine) -> Severity:
    """Classify standalone AndroidRuntime errors by severity."""
    if parsed.level == "F" or _RUNTIME_ERROR_HINT_RE.search(parsed.message):
        return "high"
    return "medium"


def analyze_logcat_text(
    log_text: str,
    source: Literal["paste", "upload"] = "paste",
    filename: Optional[str] = None,
) -> LogAnalysisResponse:
    """Parse raw Android logcat text and detect crashes, ANRs, and common errors."""
    raw_lines = log_text.splitlines()
    truncated = False

    if len(raw_lines) > settings.max_log_lines:
        raw_lines = raw_lines[: settings.max_log_lines]
        truncated = True

    parsed_lines = [_parse_line(idx + 1, line) for idx, line in enumerate(raw_lines)]
    non_empty_lines = sum(1 for item in parsed_lines if item.raw.strip())

    detected_errors: list[DetectedError] = []
    type_counts: Counter[str] = Counter()
    severity_counts: Counter[str] = Counter()

    def record_error(
        error_type: str,
        severity: Severity,
        index: int,
        parsed: ParsedLine,
    ) -> bool:
        if len(detected_errors) >= settings.max_detected_errors:
            return False

        exception_class, process_name, location, stack_trace = _extract_error_metadata(
            parsed_lines,
            index,
        )
        detected_errors.append(
            DetectedError(
                id=len(detected_errors) + 1,
                error_type=error_type,
                severity=severity,
                line_number=parsed.line_number,
                timestamp=parsed.timestamp,
                tag=parsed.tag,
                message=parsed.message or parsed.raw.strip(),
                exception_class=exception_class,
                process_name=process_name,
                location=location,
                stack_trace=stack_trace,
                context_lines=_extract_context(parsed_lines, index),
            )
        )
        type_counts[error_type] += 1
        severity_counts[severity] += 1
        return True

    anr_block_active = False
    for index, parsed in enumerate(parsed_lines):
        if not parsed.raw.strip():
            anr_block_active = False
            continue

        # Skip redundant `Reason: Input dispatching timed out` lines immediately
        # following an `ANR in ...` header (already captured as context).
        if (
            anr_block_active
            and re.match(r"^\s*Reason:\s*Input dispatching timed out\b", parsed.message, re.IGNORECASE)
        ):
            continue

        matched_specific = False
        matched_anr_header = False
        for rule in _SPECIFIC_RULES:
            if rule.pattern.search(parsed.raw):
                matched_specific = True
                if rule.error_type == "ANR" and re.search(r"\bANR in\b", parsed.raw, re.IGNORECASE):
                    matched_anr_header = True
                if not record_error(rule.error_type, rule.severity, index, parsed):
                    truncated = True
                    break

        if matched_anr_header:
            anr_block_active = True
        elif not _CONTINUATION_RE.match(parsed.message):
            anr_block_active = False

        if truncated and len(detected_errors) >= settings.max_detected_errors:
            break

        # Detect AndroidRuntime errors that were not already captured by a specific rule.
        if not matched_specific and _is_android_runtime_error(parsed):
            if not record_error("AndroidRuntime", _runtime_severity(parsed), index, parsed):
                truncated = True
                break

    total_errors = len(detected_errors)
    if total_errors == 0:
        message = (
            "No known Android errors, crashes, or ANRs were detected in the supplied logcat text."
        )
    else:
        plural = "issue" if total_errors == 1 else "issues"
        message = f"Detected {total_errors} {plural} across {non_empty_lines} non-empty log lines."
        if truncated:
            message += " (Output was truncated to stay within safe local limits.)"

    summary = LogSummary(
        total_lines=len(parsed_lines),
        non_empty_lines=non_empty_lines,
        total_errors=total_errors,
        critical_count=severity_counts.get("critical", 0),
        high_count=severity_counts.get("high", 0),
        medium_count=severity_counts.get("medium", 0),
        counts_by_type=dict(type_counts.most_common()),
        has_errors=total_errors > 0,
        truncated=truncated,
    )

    return LogAnalysisResponse(
        source=source,
        filename=filename,
        summary=summary,
        errors=detected_errors,
        message=message,
    )
