"""Application configuration loaded from environment variables."""

from pathlib import Path
import os

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"

# Load variables from .env using an explicit absolute path (override stale empty shell vars).
load_dotenv(ENV_FILE, override=True)


def _parse_float_env(name: str, default: float, min_val: float, max_val: float) -> float:
    """Safely parse a bounded float environment variable."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return max(min_val, min(max_val, value))


class Settings:
    """Central settings for Android App Doctor."""

    app_name: str = "Android App Doctor"
    app_version: str = "0.4.0"
    stage: str = "Phase 3 - Gemini AI Diagnosis"

    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    gemini_timeout_seconds: float = _parse_float_env("GEMINI_TIMEOUT_SECONDS", 30.0, 5.0, 120.0)
    adb_path: str = os.getenv("ADB_PATH", "adb").strip() or "adb"
    database_path: Path = BASE_DIR / os.getenv("DATABASE_PATH", "data/app_doctor.db")

    # Safe input limits for local logcat demo mode
    max_log_bytes: int = 2 * 1024 * 1024  # 2 MB
    max_log_lines: int = 25000
    max_detected_errors: int = 200

    # Safe limits for optional Gemini diagnosis payloads
    max_ai_errors_per_request: int = 20
    max_ai_stack_frames: int = 8

    _env_mtime_ns: int | None = None

    def __init__(self) -> None:
        self._env_mtime_ns = self._current_env_mtime()

    @staticmethod
    def _current_env_mtime() -> int | None:
        try:
            return ENV_FILE.stat().st_mtime_ns
        except OSError:
            return None

    def refresh_env(self) -> None:
        """Reload Gemini settings from .env if the file changed since last load.

        uvicorn --reload does not watch .env files, so this prevents stale
        'Not Configured' status after editing .env while the server is running.
        """
        current_mtime = self._current_env_mtime()
        if current_mtime is None or current_mtime == self._env_mtime_ns:
            return

        load_dotenv(ENV_FILE, override=True)
        self.gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
        self.gemini_model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
        self.gemini_timeout_seconds = _parse_float_env("GEMINI_TIMEOUT_SECONDS", 30.0, 5.0, 120.0)
        self._env_mtime_ns = current_mtime

    @property
    def gemini_configured(self) -> bool:
        """Return True if a non-placeholder Gemini API key is set."""
        return bool(self.gemini_api_key) and self.gemini_api_key != "your_gemini_api_key_here"


settings = Settings()
