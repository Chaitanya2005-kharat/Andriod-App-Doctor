"""Automated backend tests for Phase 1 stabilisation.

Run from the project root with:
    python -m unittest discover -s tests -v
"""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.config import BASE_DIR, settings
from app.log_parser import analyze_logcat_text
from app.main import app

SAMPLE_LOGCAT = """12-20 12:15:29.801  1042  1042 I ActivityManager: Start proc 2480:com.example.shopapp/u0a152 for top-activity
12-20 12:15:30.120  2480  2480 D MainActivity: Loading user profile screen
12-20 12:15:30.245  2480  2480 E AndroidRuntime: FATAL EXCEPTION: main
12-20 12:15:30.245  2480  2480 E AndroidRuntime: Process: com.example.shopapp, PID: 2480
12-20 12:15:30.245  2480  2480 E AndroidRuntime: java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String com.example.shopapp.User.getName()' on a null object reference
12-20 12:15:30.245  2480  2480 E AndroidRuntime:     at android.app.Activity.performCreate(Activity.java:8595)
12-20 12:15:30.245  2480  2480 E AndroidRuntime:     at com.example.shopapp.MainActivity.onCreate(MainActivity.java:42)
12-20 12:15:31.010  2480  2512 E ImageLoader: java.lang.OutOfMemoryError: Failed to allocate a 16777232 byte allocation
12-20 12:15:32.500  1042  1105 E ActivityManager: ANR in com.example.shopapp (com.example.shopapp/.CheckoutActivity)
12-20 12:15:32.500  1042  1105 E ActivityManager: Reason: Input dispatching timed out (Waiting because no window has focus)
12-20 12:15:33.112  2480  2480 W FragmentManager: java.lang.IllegalStateException: Can not perform this action after onSaveInstanceState
12-20 12:15:34.004  2480  2480 E LocationHelper: java.lang.SecurityException: uid 10152 does not have android.permission.ACCESS_FINE_LOCATION.
12-20 12:15:34.450  2480  2480 E AndroidRuntime: Error reporting crash to system server"""


class TestLogParser(unittest.TestCase):
    """Tests for local logcat parsing, detection, and stack trace metadata."""

    def test_detects_all_seven_required_error_types(self) -> None:
        result = analyze_logcat_text(SAMPLE_LOGCAT)
        expected = {
            "FATAL EXCEPTION",
            "NullPointerException",
            "IllegalStateException",
            "ANR",
            "OutOfMemoryError",
            "SecurityException",
            "AndroidRuntime",
        }
        self.assertEqual(set(result.summary.counts_by_type.keys()), expected)
        self.assertEqual(result.summary.total_errors, 7)
        self.assertEqual(result.summary.critical_count, 3)
        self.assertEqual(result.summary.high_count, 4)
        self.assertEqual(result.summary.medium_count, 0)
        self.assertTrue(result.summary.has_errors)
        self.assertFalse(result.summary.truncated)

    def test_prioritizes_app_frame_location_over_framework_frame(self) -> None:
        result = analyze_logcat_text(SAMPLE_LOGCAT)
        fatal = next(e for e in result.errors if e.error_type == "FATAL EXCEPTION")
        npe = next(e for e in result.errors if e.error_type == "NullPointerException")
        anr = next(e for e in result.errors if e.error_type == "ANR")

        self.assertEqual(fatal.process_name, "com.example.shopapp")
        self.assertEqual(fatal.exception_class, "java.lang.NullPointerException")
        self.assertEqual(
            fatal.location,
            "com.example.shopapp.MainActivity.onCreate (MainActivity.java:42)",
        )
        self.assertEqual(npe.exception_class, "java.lang.NullPointerException")
        self.assertEqual(
            npe.location,
            "com.example.shopapp.MainActivity.onCreate (MainActivity.java:42)",
        )
        self.assertTrue(any("MainActivity.java:42" in line for line in npe.stack_trace))
        self.assertEqual(anr.process_name, "com.example.shopapp")

    def test_handles_kotlin_raw_stack_trace_and_caused_by(self) -> None:
        raw_trace = (
            "java.lang.IllegalStateException: State lost\n"
            "    at androidx.fragment.app.Fragment.requireContext(Fragment.java:900)\n"
            "    at com.example.ui.ProfileFragment.onResume(ProfileFragment.kt:88)\n"
            "Caused by: java.lang.NullPointerException: token was null\n"
            "    at com.example.auth.SessionManager.getToken(SessionManager.kt:19)\n"
            "    ... 4 more\n"
        )
        result = analyze_logcat_text(raw_trace)
        self.assertEqual(result.summary.total_errors, 2)
        ise = next(e for e in result.errors if e.error_type == "IllegalStateException")
        self.assertEqual(
            ise.location,
            "com.example.ui.ProfileFragment.onResume (ProfileFragment.kt:88)",
        )
        self.assertTrue(any(line.startswith("Caused by:") for line in ise.stack_trace))
        self.assertTrue(any("... 4 more" in line for line in ise.stack_trace))

    def test_falls_back_to_framework_frame_when_no_app_frame_exists(self) -> None:
        log = (
            "java.lang.NullPointerException: internal\n"
            "    at android.view.View.draw(View.java:2000)\n"
        )
        result = analyze_logcat_text(log)
        self.assertEqual(result.summary.total_errors, 1)
        self.assertEqual(result.errors[0].location, "android.view.View.draw (View.java:2000)")

    def test_supports_brief_and_time_logcat_formats(self) -> None:
        mixed = (
            "E/AndroidRuntime( 999): java.lang.NullPointerException: boom\n"
            "12-20 12:00:00.000 E/MyTag( 100): Application Not Responding detected\n"
            "12-20 12:00:01.000  100  100 E SecurityGuard: SecurityException: denied\n"
        )
        result = analyze_logcat_text(mixed)
        self.assertEqual(
            set(result.summary.counts_by_type.keys()),
            {"NullPointerException", "ANR", "SecurityException"},
        )
        self.assertEqual(result.summary.total_errors, 3)

    def test_clean_log_reports_no_errors(self) -> None:
        clean = (
            "12-20 12:00:00.100  1000  1000 I MainActivity: App started cleanly\n"
            "12-20 12:00:01.200  1000  1000 D Network: HTTP 200 OK\n"
        )
        result = analyze_logcat_text(clean)
        self.assertFalse(result.summary.has_errors)
        self.assertEqual(result.summary.total_errors, 0)
        self.assertIn("No known Android errors", result.message)

    def test_truncates_when_line_limit_exceeded(self) -> None:
        huge_lines = "\n".join(
            f"12-20 12:00:00.000  100  100 I App: line {i}" for i in range(50)
        )
        with patch.object(settings, "max_log_lines", 20):
            result = analyze_logcat_text(huge_lines)
        self.assertTrue(result.summary.truncated)
        self.assertEqual(result.summary.total_lines, 20)

    def test_truncates_when_error_limit_exceeded(self) -> None:
        spam = "\n".join("NullPointerException: repeat" for _ in range(15))
        with patch.object(settings, "max_detected_errors", 5):
            result = analyze_logcat_text(spam)
        self.assertTrue(result.summary.truncated)
        self.assertEqual(result.summary.total_errors, 5)


class TestApiAndUploads(unittest.TestCase):
    """Integration tests for FastAPI endpoints and safe file upload validation."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._db_patcher = patch.object(
            settings,
            "database_path",
            Path(cls._tmpdir.name) / "phase1_test.db",
        )
        cls._db_patcher.start()
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._db_patcher.stop()
        cls._tmpdir.cleanup()

    def test_health_and_static_assets(self) -> None:
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        data = health.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["mode"], "read_only")
        self.assertIn("adb", data)
        self.assertIn("gemini_configured", data)

        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertIn("/static/app.js", index.text)

        js = self.client.get("/static/app.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("/api/logs/upload", js.text)

    def test_sample_paste_endpoint(self) -> None:
        response = self.client.post("/api/logs/analyze", json={"log_text": SAMPLE_LOGCAT})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["source"], "paste")
        self.assertEqual(data["summary"]["total_errors"], 7)

    def test_paste_validation_rejects_empty_binary_and_oversized(self) -> None:
        r_empty = self.client.post("/api/logs/analyze", json={"log_text": "   \n\t  "})
        self.assertEqual(r_empty.status_code, 400)

        r_bin = self.client.post("/api/logs/analyze", json={"log_text": "abc\x00def"})
        self.assertEqual(r_bin.status_code, 400)

        oversized = "x" * (settings.max_log_bytes + 16)
        r_big = self.client.post("/api/logs/analyze", json={"log_text": oversized})
        self.assertEqual(r_big.status_code, 413)

    def test_upload_valid_encodings_and_content_types(self) -> None:
        cases = [
            ("utf8.txt", SAMPLE_LOGCAT.encode("utf-8"), "text/plain", 7),
            ("utf8_bom.txt", SAMPLE_LOGCAT.encode("utf-8-sig"), "text/plain", 7),
            ("utf16_le.txt", SAMPLE_LOGCAT.encode("utf-16"), "text/plain", 7),
            (
                "utf16_be.txt",
                b"\xfe\xff" + SAMPLE_LOGCAT.encode("utf-16-be"),
                "text/plain",
                7,
            ),
            ("cp1252.txt", b"FATAL EXCEPTION: main \x96 dash\n", "text/plain", 1),
            ("xlog.txt", SAMPLE_LOGCAT.encode("utf-8"), "text/x-log", 7),
            ("axlog.txt", SAMPLE_LOGCAT.encode("utf-8"), "application/x-log", 7),
            ("octet.txt", SAMPLE_LOGCAT.encode("utf-8"), "application/octet-stream", 7),
            ("empty_ct.txt", SAMPLE_LOGCAT.encode("utf-8"), "", 7),
            ("UPPER.TXT", SAMPLE_LOGCAT.encode("utf-8"), "text/plain", 7),
            ("clean.txt", b"12-20 12:00:00.000  100  100 I App: All good\n", "text/plain", 0),
        ]
        for filename, content, content_type, expected_errors in cases:
            with self.subTest(filename=filename, content_type=content_type):
                res = self.client.post(
                    "/api/logs/upload",
                    files={"file": (filename, content, content_type)},
                )
                self.assertEqual(res.status_code, 200, res.text)
                body = res.json()
                self.assertEqual(body["source"], "upload")
                self.assertEqual(body["filename"], filename)
                self.assertEqual(body["summary"]["total_errors"], expected_errors)

    def test_upload_sanitizes_path_traversal_filename(self) -> None:
        res = self.client.post(
            "/api/logs/upload",
            files={"file": ("../evil/path/my_log.txt", SAMPLE_LOGCAT.encode("utf-8"), "text/plain")},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["filename"], "my_log.txt")

    def test_upload_rejects_invalid_empty_binary_and_oversized_without_crashing(self) -> None:
        bad_cases = [
            ("empty.txt", b"", "text/plain", 400),
            ("whitespace.txt", b"   \r\n  ", "text/plain", 400),
            ("notes.pdf", b"hello", "application/pdf", 400),
            ("bad_ct.txt", b"hello", "image/png", 400),
            (".txt", b"hello", "text/plain", 400),
            ("binary_null.txt", b"abc\x00def", "text/plain", 400),
            ("binary_ctrl.txt", bytes(range(1, 20)) * 50, "text/plain", 400),
            ("corrupt_utf16.txt", b"\xff\xfe\x61\x00\x62", "text/plain", 400),
            ("huge.txt", b"A" * (settings.max_log_bytes + 10), "text/plain", 413),
        ]
        for filename, content, content_type, expected_status in bad_cases:
            with self.subTest(filename=filename, content_type=content_type):
                res = self.client.post(
                    "/api/logs/upload",
                    files={"file": (filename, content, content_type)},
                )
                self.assertEqual(res.status_code, expected_status, res.text)
                self.assertIn("detail", res.json())

        # Missing multipart file field should return HTTP 422 cleanly.
        r_missing = self.client.post("/api/logs/upload", data={})
        self.assertEqual(r_missing.status_code, 422)

        # Confirm the backend remains healthy after all invalid uploads.
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], "ok")


class TestReadOnlySafety(unittest.TestCase):
    """Static guardrails ensuring Phase 1 stays strictly read-only."""

    def test_adb_service_contains_no_destructive_commands_or_shell_true(self) -> None:
        import ast

        adb_source = (BASE_DIR / "app" / "adb_service.py").read_text(encoding="utf-8")
        tree = ast.parse(adb_source)

        # Check all keyword arguments for shell=True.
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant):
                        self.assertFalse(kw.value.value, "shell=True is forbidden")

        # Check executable string literals (skipping module/function docstrings).
        docstring_ids = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if (
                    node.body
                    and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)
                ):
                    docstring_ids.add(id(node.body[0].value))

        forbidden_commands = {
            "install",
            "uninstall",
            "push",
            "pm clear",
            "rm -rf",
            "reboot",
            "monkey",
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if id(node) in docstring_ids:
                    continue
                lowered = node.value.lower().strip()
                self.assertNotIn(lowered, forbidden_commands, f"Forbidden command literal: {lowered}")

    def test_log_parser_does_not_call_gemini_or_subprocess(self) -> None:
        parser_source = (BASE_DIR / "app" / "log_parser.py").read_text(encoding="utf-8")
        self.assertNotIn("google", parser_source.lower())
        self.assertNotIn("genai", parser_source.lower())
        self.assertNotIn("subprocess", parser_source.lower())


if __name__ == "__main__":
    unittest.main()
