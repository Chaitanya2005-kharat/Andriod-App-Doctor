"""Automated tests for Phase 2: SQLite Diagnostic Report History.

Uses isolated temporary SQLite databases so real user data in data/app_doctor.db
is never touched.

Run from the project root with:
    python -m unittest discover -s tests -v
"""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.config import settings
from app.database import init_db
from app.main import app

CRASH_LOG = (
    "12-23 10:00:00.100  1111  1111 I MainActivity: SECRET_MARKER_RAW_LOG_LINE_DO_NOT_SAVE\n"
    "12-23 10:00:01.200  1111  1111 E AndroidRuntime: FATAL EXCEPTION: main\n"
    "12-23 10:00:01.200  1111  1111 E AndroidRuntime: Process: com.example.crashapp, PID: 1111\n"
    "12-23 10:00:01.200  1111  1111 E AndroidRuntime: java.lang.NullPointerException: missing user\n"
    "12-23 10:00:01.200  1111  1111 E AndroidRuntime:     at com.example.crashapp.HomeActivity.onCreate(HomeActivity.java:33)\n"
)

HIGH_ONLY_LOG = (
    "12-23 10:05:00.000  2222  2222 E AuthHelper: java.lang.SecurityException: permission denied\n"
)

CLEAN_LOG = (
    "12-23 10:10:00.000  3333  3333 I App: Started cleanly\n"
    "12-23 10:10:01.000  3333  3333 D Network: Request succeeded\n"
)


class TestPhase2ReportHistory(unittest.TestCase):
    """End-to-end tests for SQLite persistence and Report History API."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "nested" / "test_reports.db"
        self._db_patcher = patch.object(settings, "database_path", self.db_path)
        self._db_patcher.start()
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self._db_patcher.stop()
        self._tmpdir.cleanup()

    def test_01_database_initialization_creates_dir_table_and_indexes(self) -> None:
        self.assertFalse(self.db_path.exists())
        init_db()
        self.assertTrue(self.db_path.exists())

        conn = sqlite3.connect(str(self.db_path))
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            self.assertIn("diagnostic_reports", tables)

            columns = {
                row[1]
                for row in conn.execute("PRAGMA table_info(diagnostic_reports)").fetchall()
            }
            expected_columns = {
                "id",
                "created_at",
                "source",
                "filename",
                "total_lines",
                "total_errors",
                "critical_count",
                "high_count",
                "medium_count",
                "summary",
                "errors_json",
                "ai_diagnosis_json",
            }
            self.assertEqual(columns, expected_columns)

            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            self.assertIn("idx_diagnostic_reports_created_at", indexes)
            self.assertIn("idx_diagnostic_reports_severity", indexes)
        finally:
            conn.close()

    def test_02_save_report_from_pasted_logs_without_raw_contents(self) -> None:
        response = self.client.post("/api/logs/analyze", json={"log_text": CRASH_LOG})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["source"], "paste")
        self.assertEqual(body["summary"]["total_errors"], 2)
        self.assertIsInstance(body["report_id"], int)
        self.assertGreaterEqual(body["report_id"], 1)

        # Verify raw log line and context_lines are NOT stored in SQLite.
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute(
                "SELECT source, filename, summary, errors_json FROM diagnostic_reports WHERE id = ?",
                (body["report_id"],),
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], "paste")
            self.assertIsNone(row[1])
            self.assertNotIn("SECRET_MARKER_RAW_LOG_LINE_DO_NOT_SAVE", row[2])
            self.assertNotIn("SECRET_MARKER_RAW_LOG_LINE_DO_NOT_SAVE", row[3])
            stored_errors = json.loads(row[3])
            self.assertEqual(len(stored_errors), 2)
            for err in stored_errors:
                self.assertNotIn("context_lines", err)
                self.assertIn("stack_trace", err)
        finally:
            conn.close()

        # Validation failures must NOT save a report.
        bad = self.client.post("/api/logs/analyze", json={"log_text": "   "})
        self.assertEqual(bad.status_code, 400)
        listing = self.client.get("/api/reports").json()
        self.assertEqual(listing["total_saved"], 1)

    def test_03_save_report_from_uploaded_file_and_skip_failed_uploads(self) -> None:
        upload = self.client.post(
            "/api/logs/upload",
            files={"file": ("device_crash.txt", CRASH_LOG.encode("utf-8"), "text/plain")},
        )
        self.assertEqual(upload.status_code, 200)
        body = upload.json()
        self.assertEqual(body["source"], "upload")
        self.assertEqual(body["filename"], "device_crash.txt")
        self.assertIsInstance(body["report_id"], int)

        # Failed upload must NOT create a report.
        bad_upload = self.client.post(
            "/api/logs/upload",
            files={"file": ("notes.pdf", b"not a log", "application/pdf")},
        )
        self.assertEqual(bad_upload.status_code, 400)

        listing = self.client.get("/api/reports").json()
        self.assertEqual(listing["total_saved"], 1)
        self.assertEqual(listing["items"][0]["filename"], "device_crash.txt")

    def test_04_list_reports_ordered_newest_first(self) -> None:
        r1 = self.client.post("/api/logs/analyze", json={"log_text": CLEAN_LOG}).json()
        r2 = self.client.post("/api/logs/analyze", json={"log_text": HIGH_ONLY_LOG}).json()
        r3 = self.client.post(
            "/api/logs/upload",
            files={"file": ("latest.txt", CRASH_LOG.encode("utf-8"), "text/plain")},
        ).json()

        listing = self.client.get("/api/reports")
        self.assertEqual(listing.status_code, 200)
        data = listing.json()
        self.assertEqual(data["total"], 3)
        self.assertEqual(data["total_saved"], 3)
        returned_ids = [item["id"] for item in data["items"]]
        self.assertEqual(returned_ids, [r3["report_id"], r2["report_id"], r1["report_id"]])

    def test_05_open_individual_report_details(self) -> None:
        created = self.client.post(
            "/api/logs/upload",
            files={"file": ("detail_check.txt", CRASH_LOG.encode("utf-8"), "text/plain")},
        ).json()
        report_id = created["report_id"]

        detail = self.client.get(f"/api/reports/{report_id}")
        self.assertEqual(detail.status_code, 200)
        data = detail.json()
        self.assertEqual(data["id"], report_id)
        self.assertEqual(data["filename"], "detail_check.txt")
        self.assertEqual(data["total_errors"], 2)
        self.assertEqual(data["critical_count"], 1)
        self.assertEqual(data["high_count"], 1)
        self.assertEqual(len(data["errors"]), 2)
        npe = next(e for e in data["errors"] if e["error_type"] == "NullPointerException")
        self.assertEqual(
            npe["location"],
            "com.example.crashapp.HomeActivity.onCreate (HomeActivity.java:33)",
        )
        self.assertTrue(len(npe["stack_trace"]) >= 1)

    def test_06_delete_report(self) -> None:
        created = self.client.post("/api/logs/analyze", json={"log_text": CRASH_LOG}).json()
        report_id = created["report_id"]

        deleted = self.client.delete(f"/api/reports/{report_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["deleted"])
        self.assertEqual(deleted.json()["report_id"], report_id)

        # Deleting again or fetching returns 404.
        self.assertEqual(self.client.get(f"/api/reports/{report_id}").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/reports/{report_id}").status_code, 404)

    def test_07_export_report_as_downloadable_json(self) -> None:
        created = self.client.post(
            "/api/logs/upload",
            files={"file": ("export_me.txt", CRASH_LOG.encode("utf-8"), "text/plain")},
        ).json()
        report_id = created["report_id"]

        exported = self.client.get(f"/api/reports/{report_id}/export")
        self.assertEqual(exported.status_code, 200)
        self.assertIn("application/json", exported.headers.get("content-type", ""))
        self.assertIn(
            f'attachment; filename="android-app-doctor-report-{report_id}.json"',
            exported.headers.get("content-disposition", ""),
        )
        self.assertEqual(exported.headers.get("x-content-type-options"), "nosniff")

        payload = json.loads(exported.text)
        self.assertEqual(payload["id"], report_id)
        self.assertEqual(payload["filename"], "export_me.txt")
        self.assertEqual(len(payload["errors"]), 2)
        self.assertNotIn("SECRET_MARKER_RAW_LOG_LINE_DO_NOT_SAVE", exported.text)

    def test_08_search_and_severity_filtering_and_sql_injection_safety(self) -> None:
        self.client.post(
            "/api/logs/upload",
            files={"file": ("alpha_crash.txt", CRASH_LOG.encode("utf-8"), "text/plain")},
        )
        self.client.post(
            "/api/logs/upload",
            files={"file": ("beta_security.txt", HIGH_ONLY_LOG.encode("utf-8"), "text/plain")},
        )
        self.client.post(
            "/api/logs/upload",
            files={"file": ("gamma_clean.txt", CLEAN_LOG.encode("utf-8"), "text/plain")},
        )

        # Severity filters
        self.assertEqual(self.client.get("/api/reports?severity=critical").json()["total"], 1)
        self.assertEqual(self.client.get("/api/reports?severity=high").json()["total"], 2)
        self.assertEqual(self.client.get("/api/reports?severity=medium").json()["total"], 0)
        self.assertEqual(self.client.get("/api/reports?severity=none").json()["total"], 1)

        # Search by filename & error text
        res_file = self.client.get("/api/reports?search=alpha_crash").json()
        self.assertEqual(res_file["total"], 1)
        self.assertEqual(res_file["items"][0]["filename"], "alpha_crash.txt")

        res_err = self.client.get("/api/reports?search=SecurityException").json()
        self.assertEqual(res_err["total"], 1)
        self.assertEqual(res_err["items"][0]["filename"], "beta_security.txt")

        # LIKE wildcard escaping and SQL injection attempt must return 0 safely.
        res_wild = self.client.get("/api/reports?search=100%").json()
        self.assertEqual(res_wild["total"], 0)

        res_sqli = self.client.get("/api/reports?search=' OR '1'='1").json()
        self.assertEqual(res_sqli["total"], 0)
        self.assertEqual(res_sqli["total_saved"], 3)

    def test_09_pagination(self) -> None:
        ids = []
        for idx in range(7):
            res = self.client.post(
                "/api/logs/upload",
                files={"file": (f"log_{idx}.txt", CLEAN_LOG.encode("utf-8"), "text/plain")},
            ).json()
            ids.append(res["report_id"])

        page1 = self.client.get("/api/reports?limit=3&offset=0").json()
        page2 = self.client.get("/api/reports?limit=3&offset=3").json()
        page3 = self.client.get("/api/reports?limit=3&offset=6").json()

        self.assertEqual(page1["total"], 7)
        self.assertEqual(page1["total_saved"], 7)
        self.assertEqual(len(page1["items"]), 3)
        self.assertEqual(len(page2["items"]), 3)
        self.assertEqual(len(page3["items"]), 1)

        collected = [i["id"] for i in page1["items"] + page2["items"] + page3["items"]]
        self.assertEqual(collected, list(reversed(ids)))

    def test_10_empty_database_handling(self) -> None:
        res = self.client.get("/api/reports")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["items"], [])
        self.assertEqual(data["total"], 0)
        self.assertEqual(data["total_saved"], 0)

    def test_11_invalid_report_ids(self) -> None:
        for bad_id in ("0", "-1", "abc"):
            self.assertEqual(self.client.get(f"/api/reports/{bad_id}").status_code, 422)
            self.assertEqual(self.client.delete(f"/api/reports/{bad_id}").status_code, 422)
            self.assertEqual(self.client.get(f"/api/reports/{bad_id}/export").status_code, 422)

        self.assertEqual(self.client.get("/api/reports/99999").status_code, 404)
        self.assertEqual(self.client.delete("/api/reports/99999").status_code, 404)
        self.assertEqual(self.client.get("/api/reports/99999/export").status_code, 404)

    def test_12_persistence_across_application_restart(self) -> None:
        with TestClient(app) as client_before:
            created = client_before.post(
                "/api/logs/upload",
                files={"file": ("persist.txt", CRASH_LOG.encode("utf-8"), "text/plain")},
            ).json()
            report_id = created["report_id"]

        # Simulate a fresh app startup reading the same SQLite database file.
        with TestClient(app) as client_after:
            listing = client_after.get("/api/reports").json()
            self.assertEqual(listing["total_saved"], 1)
            self.assertEqual(listing["items"][0]["id"], report_id)

            detail = client_after.get(f"/api/reports/{report_id}")
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(detail.json()["filename"], "persist.txt")
            self.assertEqual(detail.json()["total_errors"], 2)


if __name__ == "__main__":
    unittest.main()
