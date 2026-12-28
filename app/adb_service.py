"""Strictly read-only ADB helper module.

Stage 1 only checks whether the local `adb` binary exists and reports its
version. It never modifies devices, installs/uninstalls apps, or executes
shell commands with `shell=True`.
"""

import shutil
import subprocess
from pathlib import Path

from app.config import settings
from app.schemas import AdbStatus


def _resolve_adb_binary() -> str | None:
    """Find the configured adb binary path without contacting any device."""
    configured = settings.adb_path
    candidate_path = Path(configured)

    # If the user supplied an explicit path, check if it exists as a file.
    if candidate_path.is_absolute() or ("/" in configured or "\\" in configured):
        if candidate_path.is_file():
            return str(candidate_path)
        return None

    # Otherwise, look it up on the system PATH.
    return shutil.which(configured)


def check_adb_status() -> AdbStatus:
    """Check if ADB is installed and callable (read-only `adb version`)."""
    resolved = _resolve_adb_binary()
    if not resolved:
        return AdbStatus(
            available=False,
            executable=settings.adb_path,
            resolved_path=None,
            version=None,
            message=(
                "ADB binary not found on PATH. Install Android SDK Platform-Tools "
                "or set ADB_PATH in .env. Demo mode (paste/upload logcat) works without ADB."
            ),
        )

    try:
        result = subprocess.run(
            [resolved, "version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        output = (result.stdout or result.stderr or "").strip()
        first_line = output.splitlines()[0] if output else None

        if result.returncode == 0:
            return AdbStatus(
                available=True,
                executable=settings.adb_path,
                resolved_path=resolved,
                version=first_line,
                message="ADB is available and ready for read-only diagnostics.",
            )

        return AdbStatus(
            available=False,
            executable=settings.adb_path,
            resolved_path=resolved,
            version=first_line,
            message=f"ADB exited with code {result.returncode}.",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return AdbStatus(
            available=False,
            executable=settings.adb_path,
            resolved_path=resolved,
            version=None,
            message=f"Failed to run `adb version`: {exc}",
        )
