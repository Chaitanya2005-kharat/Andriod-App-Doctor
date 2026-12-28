"""Automated mocked tests for Phase 3: Gemini AI Diagnosis.

All Gemini calls are mocked — no real API key or network access is required.
Uses isolated temporary SQLite databases so real user data is never touched.

Run from the project root with:
    python -m unittest discover -s tests -v
"""

import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from google.genai import errors as genai_errors

from app.ai_doctor import build_redacted_prompt_payload, redact_sensitive_text
from app.config import BASE_DIR, settings
from app.database import get_report
from app.main import app

MULTI_ERROR_LOG = (
    "12-23 11:00:00.100  1200  1200 E AndroidRuntime: FATAL EXCEPTION: main\n"
    "12-23 11:00:00.100  1200  1200 E AndroidRuntime: Process: com.example.demo, PID: 1200\n"
    "12-23 11:00:00.100  1200  1200 E AndroidRuntime: java.lang.NullPointerException: user=alice@example.com Authorization: Bearer abc.def.ghi\n"
    "12-23 11:00:00.100  1200  1200 E AndroidRuntime:     at com.example.demo.ProfileActivity.onCreate(ProfileActivity.java:51)\n"
    "12-23 11:00:01.000  1200  1200 E AuthClient: java.lang.SecurityException: password=supersecret api_key=AIzaSyDummyKeyValue1234567890 ip=192.168.1.44\n"
)

CLEAN_LOG = "12-23 11:05:00.000  1200  1200 I MainActivity: App started cleanly\n"

FAKE_API_KEY = "AIzaSyTEST_FAKE_KEY_NEVER_LEAK_1234567890"


def _make_valid_diagnosis_json(summary: str = "Two issues detected in com.example.demo.") -> str:
    return json.dumps(
        {
            "overall_summary": summary,
            "diagnoses": [
                {
                    "error_id": 1,
                    "error_type": "FATAL EXCEPTION",
                    "plain_english_explanation": "The app crashed on the main UI thread.",
                    "likely_root_cause": "An unhandled NullPointerException stopped MainActivity.",
                    "severity": "critical",
                    "severity_explanation": "Crashes terminate the app immediately.",
                    "confidence": "high",
                    "confidence_explanation": "FATAL EXCEPTION directly precedes the NPE frame.",
                    "suggested_fixes": ["Check for null before reading the user object."],
                    "prevention_tips": ["Enable null-safety checks in Kotlin or @Nullable annotations."],
                },
                {
                    "error_id": 2,
                    "error_type": "NullPointerException",
                    "plain_english_explanation": "Code tried to use a variable that was null.",
                    "likely_root_cause": "Profile data was not loaded before onCreate accessed it.",
                    "severity": "high",
                    "severity_explanation": "Causes immediate screen crash.",
                    "confidence": "high",
                    "confidence_explanation": "Stack trace points to ProfileActivity.java:51.",
                    "suggested_fixes": [
                        "Guard user access with a null check.",
                        "Provide a loading placeholder state.",
                    ],
                    "prevention_tips": ["Write unit tests for missing/empty user state."],
                },
            ],
        }
    )


def _mock_client_returning(response_text: str | None) -> MagicMock:
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(text=response_text)
    return mock_client


class TestPhase3Redaction(unittest.TestCase):
    """Tests for redacting secrets before any data is sent to Gemini."""

    def test_redacts_tokens_passwords_keys_emails_and_ips(self) -> None:
        raw = (
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig "
            "password=myPassword123 api_key=secret999 user=bob@company.org "
            "host=10.20.30.40 key=AIzaSy1234567890abcdefghij123456 local=127.0.0.1"
        )
        redacted, count = redact_sensitive_text(raw)
        self.assertGreaterEqual(count, 5)
        self.assertNotIn("myPassword123", redacted)
        self.assertNotIn("secret999", redacted)
        self.assertNotIn("bob@company.org", redacted)
        self.assertNotIn("10.20.30.40", redacted)
        self.assertNotIn("AIzaSy1234567890abcdefghij123456", redacted)
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", redacted)
        self.assertIn("127.0.0.1", redacted)  # loopback preserved


class TestPhase3AiDiagnosisApi(unittest.TestCase):
    """End-to-end mocked tests for Gemini AI diagnosis endpoints and SQLite storage."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "phase3_test.db"
        self._db_patcher = patch.object(settings, "database_path", self.db_path)
        self._db_patcher.start()
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self._db_patcher.stop()
        self._tmpdir.cleanup()

    def _create_sample_report(self, log_text: str = MULTI_ERROR_LOG) -> int:
        res = self.client.post("/api/logs/analyze", json={"log_text": log_text})
        self.assertEqual(res.status_code, 200)
        return res.json()["report_id"]

    def test_analysis_never_calls_gemini_automatically(self) -> None:
        with (
            patch.object(settings, "gemini_api_key", FAKE_API_KEY),
            patch("app.ai_doctor._create_genai_client") as mock_factory,
        ):
            r_paste = self.client.post("/api/logs/analyze", json={"log_text": MULTI_ERROR_LOG})
            self.assertEqual(r_paste.status_code, 200)

            r_upload = self.client.post(
                "/api/logs/upload",
                files={"file": ("auto.txt", MULTI_ERROR_LOG.encode("utf-8"), "text/plain")},
            )
            self.assertEqual(r_upload.status_code, 200)
            mock_factory.assert_not_called()

    def test_successful_diagnosis_redacts_saves_and_supports_rerun(self) -> None:
        report_id = self._create_sample_report()

        mock_client = _mock_client_returning(_make_valid_diagnosis_json("Initial AI summary"))
        with (
            patch.object(settings, "gemini_api_key", FAKE_API_KEY),
            patch.object(settings, "gemini_model", "gemini-2.5-flash"),
            patch("app.ai_doctor._create_genai_client", return_value=mock_client),
        ):
            res = self.client.post(f"/api/reports/{report_id}/diagnose")

        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(data["report_id"], report_id)
        diag = data["diagnosis"]
        self.assertEqual(diag["model"], "gemini-2.5-flash")
        self.assertEqual(diag["overall_summary"], "Initial AI summary")
        self.assertEqual(len(diag["diagnoses"]), 2)
        self.assertGreater(diag["redacted_items_count"], 0)

        # Verify sensitive secrets were redacted BEFORE calling Gemini.
        sent_contents = mock_client.models.generate_content.call_args.kwargs["contents"]
        self.assertNotIn("supersecret", sent_contents)
        self.assertNotIn("alice@example.com", sent_contents)
        self.assertNotIn("abc.def.ghi", sent_contents)
        self.assertNotIn("192.168.1.44", sent_contents)
        self.assertNotIn("AIzaSyDummyKeyValue1234567890", sent_contents)

        # Verify saved diagnosis appears in list, detail, and JSON export.
        listing = self.client.get("/api/reports").json()
        self.assertTrue(listing["items"][0]["has_ai_diagnosis"])

        detail = self.client.get(f"/api/reports/{report_id}").json()
        self.assertIsNotNone(detail["ai_diagnosis"])
        self.assertEqual(detail["ai_diagnosis"]["overall_summary"], "Initial AI summary")

        exported = self.client.get(f"/api/reports/{report_id}/export")
        self.assertEqual(exported.status_code, 200)
        self.assertEqual(
            exported.json()["ai_diagnosis"]["overall_summary"],
            "Initial AI summary",
        )
        # API key must never be stored in SQLite or leaked in API responses.
        raw_db_bytes = self.db_path.read_bytes()
        self.assertNotIn(FAKE_API_KEY.encode("utf-8"), raw_db_bytes)
        self.assertNotIn(FAKE_API_KEY, exported.text)

        # Re-running diagnosis overwrites the previous result cleanly.
        mock_client_2 = _mock_client_returning(_make_valid_diagnosis_json("Updated AI summary"))
        with (
            patch.object(settings, "gemini_api_key", FAKE_API_KEY),
            patch("app.ai_doctor._create_genai_client", return_value=mock_client_2),
        ):
            res2 = self.client.post(f"/api/reports/{report_id}/diagnose")
        self.assertEqual(res2.status_code, 200)
        detail2 = self.client.get(f"/api/reports/{report_id}").json()
        self.assertEqual(detail2["ai_diagnosis"]["overall_summary"], "Updated AI summary")

    def test_missing_api_key_returns_503_and_keeps_local_analysis_working(self) -> None:
        with patch.object(settings, "gemini_api_key", ""):
            report_id = self._create_sample_report()
            res = self.client.post(f"/api/reports/{report_id}/diagnose")
            self.assertEqual(res.status_code, 503)
            self.assertIn("GEMINI_API_KEY", res.json()["detail"])

        # Placeholder key behaves identically.
        with patch.object(settings, "gemini_api_key", "your_gemini_api_key_here"):
            res_placeholder = self.client.post(f"/api/reports/{report_id}/diagnose")
            self.assertEqual(res_placeholder.status_code, 503)

    def test_clean_report_and_invalid_report_ids(self) -> None:
        clean_id = self._create_sample_report(CLEAN_LOG)
        with (
            patch.object(settings, "gemini_api_key", FAKE_API_KEY),
            patch("app.ai_doctor._create_genai_client") as mock_factory,
        ):
            res = self.client.post(f"/api/reports/{clean_id}/diagnose")
            self.assertEqual(res.status_code, 400)
            mock_factory.assert_not_called()

        self.assertEqual(self.client.post("/api/reports/99999/diagnose").status_code, 404)
        self.assertEqual(self.client.post("/api/reports/0/diagnose").status_code, 422)
        self.assertEqual(self.client.post("/api/reports/abc/diagnose").status_code, 422)

    def test_api_failures_quota_and_timeout(self) -> None:
        report_id = self._create_sample_report()

        # Quota / rate limit (429)
        quota_client = MagicMock()
        quota_client.models.generate_content.side_effect = genai_errors.APIError(
            code=429,
            response_json={"error": {"message": "RESOURCE_EXHAUSTED quota exceeded"}},
        )
        with (
            patch.object(settings, "gemini_api_key", FAKE_API_KEY),
            patch("app.ai_doctor._create_genai_client", return_value=quota_client),
        ):
            res = self.client.post(f"/api/reports/{report_id}/diagnose")
        self.assertEqual(res.status_code, 429)

        # Generic API failure (500) must not leak FAKE_API_KEY.
        fail_client = MagicMock()
        fail_client.models.generate_content.side_effect = genai_errors.APIError(
            code=500,
            response_json={"error": {"message": f"upstream error echoing {FAKE_API_KEY}"}},
        )
        with (
            patch.object(settings, "gemini_api_key", FAKE_API_KEY),
            patch("app.ai_doctor._create_genai_client", return_value=fail_client),
        ):
            res = self.client.post(f"/api/reports/{report_id}/diagnose")
        self.assertEqual(res.status_code, 502)
        self.assertNotIn(FAKE_API_KEY, res.text)

        # Timeout
        timeout_client = MagicMock()
        timeout_client.models.generate_content.side_effect = TimeoutError("timed out")
        with (
            patch.object(settings, "gemini_api_key", FAKE_API_KEY),
            patch("app.ai_doctor._create_genai_client", return_value=timeout_client),
        ):
            res = self.client.post(f"/api/reports/{report_id}/diagnose")
        self.assertEqual(res.status_code, 504)

        # Invalid API key returned as HTTP 400 (common Gemini API behavior)
        invalid_key_client = MagicMock()
        invalid_key_client.models.generate_content.side_effect = genai_errors.APIError(
            code=400,
            response_json={
                "error": {
                    "message": "API key not valid. Please pass a valid API key.",
                    "status": "INVALID_ARGUMENT",
                }
            },
        )
        with (
            patch.object(settings, "gemini_api_key", FAKE_API_KEY),
            patch("app.ai_doctor._create_genai_client", return_value=invalid_key_client),
        ):
            res = self.client.post(f"/api/reports/{report_id}/diagnose")
        self.assertEqual(res.status_code, 502)
        self.assertIn("invalid or rejected", res.json()["detail"].lower())
        self.assertNotIn(FAKE_API_KEY, res.text)

        # Missing/unknown model (404)
        missing_model_client = MagicMock()
        missing_model_client.models.generate_content.side_effect = genai_errors.APIError(
            code=404,
            response_json={"error": {"message": "models/bad-model is not found for API version"}},
        )
        with (
            patch.object(settings, "gemini_api_key", FAKE_API_KEY),
            patch.object(settings, "gemini_model", "bad-model"),
            patch("app.ai_doctor._create_genai_client", return_value=missing_model_client),
        ):
            res = self.client.post(f"/api/reports/{report_id}/diagnose")
        self.assertEqual(res.status_code, 502)
        self.assertIn("GEMINI_MODEL", res.json()["detail"])

    def test_refresh_env_reloads_modified_dotenv_without_restart(self) -> None:
        import os
        import app.config as cfg

        temp_env = Path(self._tmpdir.name) / ".env"
        temp_env.write_text("GEMINI_API_KEY=your_gemini_api_key_here\nGEMINI_MODEL=gemini-2.5-flash\n", encoding="utf-8")

        saved_env_key = os.environ.get("GEMINI_API_KEY")
        saved_env_model = os.environ.get("GEMINI_MODEL")
        try:
            with (
                patch.object(cfg, "ENV_FILE", temp_env),
                patch.object(settings, "gemini_api_key", "your_gemini_api_key_here"),
                patch.object(settings, "gemini_model", "gemini-2.5-flash"),
                patch.object(settings, "_env_mtime_ns", 0),
            ):
                temp_env.write_text(
                    f"GEMINI_API_KEY={FAKE_API_KEY}\nGEMINI_MODEL=gemini-2.5-flash\n",
                    encoding="utf-8",
                )
                settings.refresh_env()
                self.assertTrue(settings.gemini_configured)
                self.assertEqual(settings.gemini_model, "gemini-2.5-flash")
        finally:
            if saved_env_key is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = saved_env_key
            if saved_env_model is None:
                os.environ.pop("GEMINI_MODEL", None)
            else:
                os.environ["GEMINI_MODEL"] = saved_env_model

    def test_invalid_gemini_responses_return_502(self) -> None:
        report_id = self._create_sample_report()

        bad_outputs = [
            "",  # empty
            "not json at all",  # malformed JSON
            json.dumps({"wrong": "schema"}),  # missing required fields
            json.dumps({"overall_summary": "ok", "diagnoses": []}),  # empty diagnoses list
        ]
        for bad_text in bad_outputs:
            with self.subTest(bad_text=bad_text):
                mock_client = _mock_client_returning(bad_text)
                with (
                    patch.object(settings, "gemini_api_key", FAKE_API_KEY),
                    patch("app.ai_doctor._create_genai_client", return_value=mock_client),
                ):
                    res = self.client.post(f"/api/reports/{report_id}/diagnose")
                self.assertEqual(res.status_code, 502)

    def test_health_and_frontend_never_expose_api_key(self) -> None:
        with patch.object(settings, "gemini_api_key", FAKE_API_KEY):
            health = self.client.get("/api/health")
            self.assertEqual(health.status_code, 200)
            self.assertTrue(health.json()["gemini_configured"])
            self.assertNotIn(FAKE_API_KEY, health.text)

        js_source = (BASE_DIR / "static" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("GEMINI_API_KEY", js_source)
        self.assertNotIn("AIza", js_source)

    def test_migrates_phase2_database_without_losing_reports(self) -> None:
        # Create a legacy Phase 2 schema without ai_diagnosis_json.
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE diagnostic_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    source TEXT NOT NULL,
                    filename TEXT,
                    total_lines INTEGER NOT NULL DEFAULT 0,
                    total_errors INTEGER NOT NULL DEFAULT 0,
                    critical_count INTEGER NOT NULL DEFAULT 0,
                    high_count INTEGER NOT NULL DEFAULT 0,
                    medium_count INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL,
                    errors_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                INSERT INTO diagnostic_reports
                (created_at, source, filename, total_lines, total_errors,
                 critical_count, high_count, medium_count, summary, errors_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("2026-12-23T00:00:00+00:00", "upload", "legacy.txt", 10, 0, 0, 0, 0, "Clean", "[]"),
            )
            conn.commit()
        finally:
            conn.close()

        report = get_report(1)
        self.assertIsNotNone(report)
        self.assertEqual(report.filename, "legacy.txt")
        self.assertIsNone(report.ai_diagnosis)

    def test_redaction_helper_handles_prompt_payload_limits(self) -> None:
        report_id = self._create_sample_report()
        report = get_report(report_id)
        self.assertIsNotNone(report)
        payload, redacted_count, truncated = build_redacted_prompt_payload(report)
        self.assertGreater(redacted_count, 0)
        self.assertFalse(truncated)
        self.assertEqual(len(payload["errors"]), len(report.errors))


if __name__ == "__main__":
    unittest.main()
