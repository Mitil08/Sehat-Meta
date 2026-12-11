import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch

import app as medi_app
from services.location_service import LocationInsightService


class FakeService:
    def transcribe_audio(self, uploaded_file, language_preference):
        return "test transcript", "English"

    def generate_medical_response(self, user_message, conversation, language_preference, patient_context):
        return {
            "language": "English",
            "reply": "Advice\nTest",
            "speech_text": "Test speech",
            "sections": [
                {"key": "answer", "title": "Advice", "icon": "💬", "content": "Test"},
                {"key": "food", "title": "Food Advice", "icon": "🍎", "content": "Soup"},
            ],
        }

    def synthesize_speech(self, text):
        return b"fake-audio"

    def generate_visit_summary(self, conversation, patient_context, language_preference):
        return "Main Problem\nTest"

    def generate_local_safety_guidance(self, locality, hazard):
        return {
            "title": hazard or "Risk",
            "locality": locality or "Area",
            "risks": ["Dust"],
            "care": ["Use a mask"],
        }


class FakeLocationService:
    def search_healthcare(self, location, symptoms):
        return {
            "center": {"lat": 17.4, "lon": 78.4, "display_name": location or "Hyderabad"},
            "specialty_query": "cardiologist",
            "consultation_reason": "Heart-related complaints usually need cardiology review.",
            "places": [
                {
                    "name": "Test Hospital",
                    "type": "hospital",
                    "specialty": "cardiology",
                    "opening_hours": "9 AM - 6 PM",
                    "phone": "1234567890",
                    "website": "",
                    "address": "Hyderabad",
                    "lat": 17.4,
                    "lon": 78.4,
                    "distance_km": 1.2,
                    "reason": "Suitable for specialist review.",
                }
            ],
            "map_query": "cardiologist near Hyderabad",
        }

    def search_local_risks(self, location):
        return {
            "center": {"lat": 17.4, "lon": 78.4, "display_name": location or "Industrial Area"},
            "risks": [{"name": "Test Dumpyard", "type": "dumpyard", "distance_km": 2.5}],
        }

    def get_weather(self, location):
        return {
            "location": location or "Hyderabad",
            "current": {
                "temperature_2m": 31,
                "apparent_temperature": 34,
                "relative_humidity_2m": 58,
                "wind_speed_10m": 16,
            },
            "today": {
                "max_temp": 34,
                "min_temp": 24,
                "rain_chance": 25,
            },
        }

    def build_weather_precautions(self, weather):
        return ["Drink enough water and avoid strong afternoon sun."]

class ProductionConfigTests(unittest.TestCase):
    def test_valid_gcs_production_config(self):
        from services.config_service import validate_production_config

        config = validate_production_config({
            "FLASK_SECRET_KEY": "s" * 48,
            "DATABASE_URL": "postgresql://synthetic:synthetic@localhost:5432/sehatmeta",
            "STORAGE_BACKEND": "gcs",
            "GCS_BUCKET_NAME": "synthetic-private-bucket",
        })
        self.assertEqual(config.storage_backend, "gcs")

    def test_invalid_production_configs_are_rejected(self):
        from services.config_service import ProductionConfigError, validate_production_config

        base = {
            "FLASK_SECRET_KEY": "s" * 48,
            "DATABASE_URL": "postgresql://synthetic:synthetic@localhost:5432/sehatmeta",
            "STORAGE_BACKEND": "gcs",
            "GCS_BUCKET_NAME": "synthetic-private-bucket",
        }
        invalid = [
            {**base, "FLASK_SECRET_KEY": "short"},
            {**base, "DATABASE_URL": "sqlite:///medi_ai.db"},
            {**base, "DATABASE_URL": "postgresql://invalid"},
            {**base, "STORAGE_BACKEND": "unknown"},
            {**base, "GCS_BUCKET_NAME": ""},
            {**base, "STORAGE_BACKEND": "local"},
            {**base, "AI_PROVIDER_ENABLED": "true", "OPENAI_API_KEY": "", "OPENAI_BASE_URL": ""},
            {**base, "AI_PROVIDER_ENABLED": "maybe"},
        ]
        for config in invalid:
            with self.subTest(config=config):
                with self.assertRaises(ProductionConfigError):
                    validate_production_config(config)

class SchemaMigrationTests(unittest.TestCase):
    def test_sqlite_migration_is_repeatable_and_records_version(self):
        from scripts.schema_migrate import migrate

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "migration.db")
            self.assertEqual(migrate("", db_path), 1)
            self.assertEqual(migrate("", db_path), 1)
            connection = __import__("sqlite3").connect(db_path)
            try:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertIn("schema_migrations", tables)
                self.assertIn("users", tables)
                self.assertIn("doctor_passports", tables)
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM schema_migrations"
                    ).fetchone()[0],
                    1,
                )
            finally:
                connection.close()


class FlaskAppTests(unittest.TestCase):
    def setUp(self):
        medi_app.app.config["TESTING"] = True
        medi_app.assistant_service = FakeService()
        medi_app.location_service = FakeLocationService()
        original_db_path = medi_app.DATABASE_PATH
        self.addCleanup(setattr, medi_app, "DATABASE_PATH", original_db_path)

        temp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self._test_db_path = temp_db.name
        temp_db.close()
        self.addCleanup(lambda: os.path.exists(self._test_db_path) and os.remove(self._test_db_path))

        medi_app.DATABASE_PATH = self._test_db_path
        medi_app.init_db()
        self.client = medi_app.app.test_client()

    def get_csrf_token(self):
        import re
        response = self.client.get("/login")
        match = re.search(rb'<meta name="csrf-token" content="([^"]+)"', response.data)
        self.assertIsNotNone(match)
        return match.group(1).decode("utf-8")

    def register_and_login(self):
        token = self.get_csrf_token()
        self.client.post(
            "/register",
            data={
                "csrf_token": token,
                "full_name": "Test User",
                "email": "test@example.com",
                "password": "password123",
                "location": "Hyderabad",
            },
            follow_redirects=True,
        )
        return self.client.post(
            "/login",
            data={"csrf_token": token, "email": "test@example.com", "password": "password123"},
            follow_redirects=True,
        )

    def logout(self):
        token = self.get_csrf_token()
        return self.client.post(
            "/logout",
            headers={"X-CSRF-Token": token},
            follow_redirects=True,
        )

    def import_app_with_environment(self, environment):
        return subprocess.run(
            [
                sys.executable,
                "-c",
                "import app, json; print(json.dumps({"
                "'secure': app.app.config['SESSION_COOKIE_SECURE'], "
                "'httponly': app.app.config['SESSION_COOKIE_HTTPONLY'], "
                "'samesite': app.app.config['SESSION_COOKIE_SAMESITE'], "
                "'reload': app.app.config['TEMPLATES_AUTO_RELOAD'], "
                "'debug': app.app.config['DEBUG'], "
                "'secret_length': len(app.app.secret_key)}))",
            ],
            cwd=os.path.dirname(medi_app.__file__),
            env=environment,
            capture_output=True,
            text=True,
        )

    def build_text_pdf(self):
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        writer = PdfWriter()
        page = writer.add_blank_page(width=300, height=300)
        font_dict = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_dict})
        })
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 10 250 Td (Glucose 105 mg/dL; report value) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
        buffer = io.BytesIO()
        writer.write(buffer)
        return buffer.getvalue()

    def test_health_route(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "ok")

    def test_legacy_stylesheet_alias(self):
        response = self.client.get("/static/style.css")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"/static/css/styles.css", response.data)
        response.close()

    def test_about_page(self):
        self.register_and_login()
        response = self.client.get("/about")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Why Sehat Meta exists", response.data)

    def test_summary_page(self):
        self.register_and_login()
        response = self.client.get("/summary")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Doctor Summary", response.data)

    def test_login_and_register_pages(self):
        register_response = self.client.get("/register")
        login_response = self.client.get("/login")
        self.assertEqual(register_response.status_code, 200)
        self.assertEqual(login_response.status_code, 200)

    def test_register_and_login_flow(self):
        login_response = self.register_and_login()
        self.assertEqual(login_response.status_code, 200)
        self.assertIn(b"Logged in successfully", login_response.data)

    def test_protected_pages_require_login(self):
        response = self.client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_location_pages(self):
        self.register_and_login()
        hospital_response = self.client.get("/hospital-finder?location=Hyderabad&symptoms=chest%20pain")
        weather_response = self.client.get("/weather?location=Hyderabad")
        legacy_response = self.client.get("/location-safety?locality=Industrial%20Area")
        self.assertEqual(hospital_response.status_code, 200)
        self.assertEqual(weather_response.status_code, 200)
        self.assertEqual(legacy_response.status_code, 302)
        self.assertIn(b"Hospital and Doctor Finder", hospital_response.data)
        self.assertIn(b"Today Weather Guide", weather_response.data)
        self.assertIn(b"Test Hospital", hospital_response.data)
        self.assertIn(b"Drink enough water", weather_response.data)

    def test_chat_route(self):
        self.register_and_login()
        token = self.get_csrf_token()
        response = self.client.post(
            "/api/chat",
            headers={"X-CSRF-Token": token},
            json={
                "message": "I have fever",
                "language": "English",
                "speak_response": False,
                "messages": [],
                "age_group": "Adult",
                "conditions": "",
                "medications": "",
                "focus": "symptoms",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["language"], "English")
        self.assertTrue(len(response.json["sections"]) >= 1)

    def test_summary_route(self):
        self.register_and_login()
        token = self.get_csrf_token()
        response = self.client.post(
            "/api/chat-summary",
            headers={"X-CSRF-Token": token},
            json={
                "language": "English",
                "messages": [{"role": "user", "content": "I have cough"}],
                "age_group": "Adult",
                "conditions": "Asthma",
                "medications": "Paracetamol",
                "focus": "symptoms",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Main Problem", response.json["summary"])

    def test_transcribe_route(self):
        self.register_and_login()
        token = self.get_csrf_token()
        response = self.client.post(
            "/api/transcribe",
            headers={"X-CSRF-Token": token},
            data={"audio": (io.BytesIO(b"abc"), "recording.webm")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["transcript"], "test transcript")
        self.assertEqual(response.json["detected_language"], "English")

    def test_api_requires_login(self):
        token = self.get_csrf_token()
        response = self.client.post("/api/chat", headers={"X-CSRF-Token": token}, json={"message": "Hello"})
        self.assertEqual(response.status_code, 401)

    def test_location_service_accepts_only_http_external_urls(self):
        service = LocationInsightService()
        self.assertEqual(
            service.sanitize_external_url("https://example.org/hospital"),
            "https://example.org/hospital",
        )
        self.assertEqual(
            service.sanitize_external_url("http://example.org/hospital"),
            "http://example.org/hospital",
        )
        for unsafe in (
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "ftp://example.org/file",
            "file:///tmp/report",
            "//example.org/hospital",
            "https://user:password@example.org/hospital",
        ):
            self.assertEqual(service.sanitize_external_url(unsafe), "")

    def test_hospital_finder_omits_unsafe_external_website(self):
        class UnsafeWebsiteLocationService(FakeLocationService):
            def search_healthcare(self, location, symptoms):
                result = super().search_healthcare(location, symptoms)
                result["places"][0]["website"] = "javascript:alert(1)"
                return result

        self.register_and_login()
        token = self.get_csrf_token()
        original_service = medi_app.location_service
        medi_app.location_service = UnsafeWebsiteLocationService()
        try:
            response = self.client.get(
                "/hospital-finder?location=Hyderabad&symptoms=chest",
            )
        finally:
            medi_app.location_service = original_service
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"javascript:", response.data)
        self.assertNotIn(b'>Website<', response.data)

    def test_location_service_handles_gateway_timeout(self):
        service = LocationInsightService()
        timeout_error = urllib.error.HTTPError(
            url="https://overpass-api.de/api/interpreter",
            code=504,
            msg="Gateway Timeout",
            hdrs=None,
            fp=None,
        )
        with patch("services.location_service.urllib.request.urlopen", side_effect=timeout_error):
            result = service.search_healthcare("Hyderabad", "chest pain")
        self.assertIsNone(result["center"])
        self.assertEqual(result["places"], [])

    def test_database_isolation_uses_temp_db(self):
        self.assertEqual(medi_app.DATABASE_PATH, self._test_db_path)
        self.assertNotEqual(
            os.path.abspath(medi_app.DATABASE_PATH),
            os.path.abspath(os.path.join(os.path.dirname(medi_app.__file__), "medi_ai.db")),
        )
        self.register_and_login()
        connection = medi_app.get_db_connection()
        try:
            count = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 1)

    def test_import_does_not_create_db_on_import(self):
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as tmpdir:
            app_copy = os.path.join(tmpdir, "app.py")
            with open(medi_app.__file__, "r", encoding="utf-8") as src:
                with open(app_copy, "w", encoding="utf-8") as dst:
                    dst.write(src.read())

            services_dir = os.path.join(tmpdir, "services")
            os.makedirs(services_dir, exist_ok=True)
            for fname in ("__init__.py", "location_service.py", "openai_service.py", "report_service.py", "knowledge_service.py", "passport_service.py", "ai_quality_service.py", "fhir_service.py", "db_service.py", "storage_service.py", "orphan_cleanup_service.py", "config_service.py"):
                src_path = os.path.join(os.path.dirname(medi_app.__file__), "services", fname)
                if os.path.exists(src_path):
                    with open(src_path, "r", encoding="utf-8") as s, open(os.path.join(services_dir, fname), "w", encoding="utf-8") as d:
                        d.write(s.read())

            result = subprocess.run(
                [sys.executable, "-c", "import app"],
                cwd=tmpdir,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(result.returncode, 0)
            self.assertFalse(os.path.exists(os.path.join(tmpdir, "medi_ai.db")))

    def test_account_switching_renders_distinct_user_ids(self):
        token = self.get_csrf_token()
        self.client.post(
            "/register",
            data={"csrf_token": token, "full_name": "User A", "email": "a@example.com", "password": "password123", "location": "Hyderabad"},
            follow_redirects=True,
        )
        self.client.post(
            "/register",
            data={"csrf_token": token, "full_name": "User B", "email": "b@example.com", "password": "password123", "location": "Chennai"},
            follow_redirects=True,
        )

        self.client.post("/login", data={"csrf_token": token, "email": "a@example.com", "password": "password123"}, follow_redirects=True)
        page_a = self.client.get("/")
        self.assertIn(b'data-user-id="1"', page_a.data)

        self.logout()
        token = self.get_csrf_token()
        self.client.post("/login", data={"csrf_token": token, "email": "b@example.com", "password": "password123"}, follow_redirects=True)
        page_b = self.client.get("/")
        self.assertIn(b'data-user-id="2"', page_b.data)

        self.logout()
        token = self.get_csrf_token()
        self.client.post("/login", data={"csrf_token": token, "email": "a@example.com", "password": "password123"}, follow_redirects=True)
        page_a_again = self.client.get("/")
        self.assertIn(b'data-user-id="1"', page_a_again.data)

    def test_frontend_storage_keys_are_user_scoped(self):
        js_path = os.path.join(os.path.dirname(medi_app.__file__), "static", "js", "app.js")
        with open(js_path, "r", encoding="utf-8") as handle:
            js_source = handle.read()

        self.assertIn("function contextStorageKey()", js_source)
        self.assertIn("return `medi-context-${userKeySuffix()}`;", js_source)
        self.assertIn("function summaryStorageKey()", js_source)
        self.assertIn("return `medi-summary-${userKeySuffix()}`;", js_source)
        self.assertIn("function quarantineLegacyGlobalKeys()", js_source)
        self.assertIn("function clearInMemoryPatientState()", js_source)
        self.assertIn("function clearPersistedPatientState()", js_source)
        self.assertIn("clearPersistedPatientState();", js_source)
        self.assertIn("medi-legacy-context-quarantine", js_source)
        self.assertIn("medi-legacy-summary-quarantine", js_source)

    def test_production_requires_secret_key(self):
        environment = os.environ.copy()
        for key in ("APP_ENV", "FLASK_ENV", "FLASK_SECRET_KEY"):
            environment.pop(key, None)
        environment["APP_ENV"] = "production"
        result = self.import_app_with_environment(environment)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FLASK_SECRET_KEY must contain at least 32 bytes", result.stderr)

    def test_production_rejects_short_secret_key(self):
        with patch.dict(os.environ, {"FLASK_SECRET_KEY": "too-short"}, clear=False):
            with self.assertRaisesRegex(RuntimeError, "at least 32 bytes"):
                medi_app.resolve_secret_key("production")

    def test_production_cookie_configuration(self):
        environment = os.environ.copy()
        for key in ("APP_ENV", "FLASK_ENV", "FLASK_SECRET_KEY"):
            environment.pop(key, None)
        environment["APP_ENV"] = "production"
        environment["FLASK_SECRET_KEY"] = "test-only-production-key-" + ("x" * 40)
        environment["DATABASE_URL"] = "postgresql://synthetic:synthetic@localhost:5432/sehatmeta"
        environment["STORAGE_BACKEND"] = "gcs"
        environment["GCS_BUCKET_NAME"] = "synthetic-private-bucket"
        environment["AI_PROVIDER_ENABLED"] = "false"
        result = self.import_app_with_environment(environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "secure": True,
                "httponly": True,
                "samesite": "Lax",
                "reload": False,
                "debug": False,
                "secret_length": len(environment["FLASK_SECRET_KEY"]),
            },
        )

    def test_development_startup_uses_ephemeral_key_and_allows_http(self):
        environment = os.environ.copy()
        for key in ("APP_ENV", "FLASK_ENV", "FLASK_SECRET_KEY"):
            environment.pop(key, None)
        environment["APP_ENV"] = "development"
        environment["FLASK_SECRET_KEY"] = ""
        result = self.import_app_with_environment(environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads(result.stdout)
        self.assertFalse(config["secure"])
        self.assertTrue(config["httponly"])
        self.assertEqual(config["samesite"], "Lax")
        self.assertTrue(config["reload"])
        self.assertFalse(config["debug"])
        self.assertEqual(config["secret_length"], 64)

    def test_csrf_protection_blocks_missing_token(self):
        self.register_and_login()
        api_resp = self.client.post("/api/chat", json={"message": "Hello"})
        self.assertEqual(api_resp.status_code, 403)
        form_resp = self.client.post("/login", data={"email": "a@example.com", "password": "x"})
        self.assertEqual(form_resp.status_code, 403)

    def test_internal_exception_not_exposed(self):
        class BrokenService(FakeService):
            def generate_medical_response(self, *args, **kwargs):
                raise RuntimeError("sensitive internal db trace")

        medi_app.assistant_service = BrokenService()
        self.register_and_login()
        token = self.get_csrf_token()
        resp = self.client.post("/api/chat", headers={"X-CSRF-Token": token}, json={"message": "Hello"})
        self.assertEqual(resp.status_code, 502)
        self.assertNotIn("sensitive internal db trace", resp.json["error"])
        self.assertEqual(resp.json["error"], "The AI provider did not respond. Please try again.")

    def test_debug_mode_disabled_by_default(self):
        self.assertFalse(medi_app.app.debug)

    def test_security_headers_are_present(self):
        response = self.client.get("/login")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(
            response.headers["Content-Security-Policy"],
            "base-uri 'self'; form-action 'self'; frame-ancestors 'none'",
        )

    def test_oversized_request_returns_safe_413(self):
        self.register_and_login()
        token = self.get_csrf_token()
        original_limit = medi_app.app.config["MAX_CONTENT_LENGTH"]
        medi_app.app.config["MAX_CONTENT_LENGTH"] = 1024
        try:
            response = self.client.post(
                "/api/fhir/import/preview",
                headers={"X-CSRF-Token": token},
                data=b"x" * 2048,
                content_type="application/fhir+json",
            )
        finally:
            medi_app.app.config["MAX_CONTENT_LENGTH"] = original_limit
        self.assertEqual(response.status_code, 413)
        self.assertEqual(
            response.json["error"],
            f"Request is too large. Maximum request size is {medi_app.MAX_REQUEST_BYTES // (1024 * 1024)} MiB.",
        )

    def test_report_upload_rejects_oversized_file_before_full_read(self):
        self.register_and_login()
        token = self.get_csrf_token()
        with patch.object(medi_app, "MAX_REPORT_BYTES", 1024):
            response = self.client.post(
                "/api/reports/upload",
                headers={"X-CSRF-Token": token},
                data={"report": (io.BytesIO(b"x" * 2048), "large.txt")},
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json["error"], "File exceeds the 10 MB maximum upload size.")

    def test_get_logout_does_not_change_session_and_post_requires_csrf(self):
        self.register_and_login()
        get_response = self.client.get("/logout")
        self.assertEqual(get_response.status_code, 405)
        self.assertEqual(self.client.get("/vault").status_code, 200)

        self.assertEqual(self.client.post("/logout").status_code, 403)
        self.assertEqual(self.client.get("/vault").status_code, 200)

        self.assertEqual(self.logout().status_code, 200)
        self.assertEqual(self.client.get("/vault", follow_redirects=False).status_code, 302)

    def test_unhandled_production_error_returns_generic_response(self):
        original_env = medi_app.app.config["APP_ENV"]
        medi_app.app.config["APP_ENV"] = "production"
        try:
            with medi_app.app.test_request_context("/api/test-error"):
                response, status = medi_app.handle_unexpected_error(
                    RuntimeError("synthetic-secret-token")
                )
        finally:
            medi_app.app.config["APP_ENV"] = original_env
        self.assertEqual(status, 500)
        self.assertEqual(response.json["error"], "An internal error occurred.")
        self.assertNotIn("health-records", response.get_data(as_text=True))

    def test_production_exception_logging_omits_exception_details(self):
        from services.openai_service import _log_provider_failure, logger as provider_logger

        with patch.dict(medi_app.app.config, {"APP_ENV": "production"}):
            with patch.object(medi_app.app.logger, "exception") as app_trace:
                with patch.object(medi_app.app.logger, "error") as app_error:
                    medi_app.log_application_exception("Test failure")
        app_trace.assert_not_called()
        app_error.assert_called_once_with("Test failure")

        with patch.dict(os.environ, {"APP_ENV": "production", "FLASK_ENV": "production"}, clear=False):
            with patch.object(provider_logger, "exception") as provider_trace:
                with patch.object(provider_logger, "error") as provider_error:
                    _log_provider_failure("Provider failure")
        provider_trace.assert_not_called()
        provider_error.assert_called_once_with("Provider failure")

    def test_production_audio_warning_does_not_expose_provider_error(self):
        class BrokenTTSService(FakeService):
            def synthesize_speech(self, text, language_preference):
                raise RuntimeError("synthetic-provider-secret")

        medi_app.assistant_service = BrokenTTSService()
        self.register_and_login()
        token = self.get_csrf_token()
        with patch.dict(medi_app.app.config, {"APP_ENV": "production"}):
            response = self.client.post(
                "/api/chat",
                headers={"X-CSRF-Token": token},
                json={"message": "Hello", "speak_response": True},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["audio_warning"], "Voice playback is unavailable right now.")
        self.assertNotIn("provider-secret", response.get_data(as_text=True))

    def test_emergency_detection_positive_all_languages_and_categories(self):
        from services.openai_service import MedicalAssistantService

        svc = MedicalAssistantService.__new__(MedicalAssistantService)
        cases = [
            ("I have severe chest pain", "English", "heart_attack"),
            ("I cant breathe properly", "English", "breathing_difficulty"),
            ("He collapsed and is unresponsive", "English", "unconsciousness"),
            ("There is heavy bleeding", "English", "severe_bleeding"),
            ("Sudden face drooping and slurred speech", "English", "stroke"),
            ("Severe allergic reaction with throat swelling", "English", "severe_allergy"),
            ("मुझे सीने में दर्द हो रहा है", "Hindi", "heart_attack"),
            ("నాకు ఛాతి నొప్పి ఉంది", "Telugu", "heart_attack"),
            ("எனக்கு மார்பு வலி உள்ளது", "Tamil", "heart_attack"),
        ]
        for text, lang, expected_cat in cases:
            res = svc.detect_emergency(text, lang)
            self.assertTrue(res["is_emergency"], f"Expected emergency for: {text}")
            self.assertEqual(res["emergency_category"], expected_cat)
            self.assertEqual(res["emergency_language"], lang)
            self.assertTrue(len(res["emergency_message"]) > 10)

    def test_emergency_detection_negated_and_ordinary_cases(self):
        from services.openai_service import MedicalAssistantService

        svc = MedicalAssistantService.__new__(MedicalAssistantService)
        safe_cases = [
            ("I do not have chest pain", "English"),
            ("मुझे सीने में दर्द नहीं है", "Hindi"),
            ("నాకు ఛాతి నొప్పి లేదు", "Telugu"),
            ("எனக்கு மார்பு வலி இல்லை", "Tamil"),
            ("I have a mild headache and slight tiredness", "English"),
        ]
        for text, lang in safe_cases:
            res = svc.detect_emergency(text, lang)
            self.assertFalse(res["is_emergency"], f"Expected non-emergency for: {text}")

    def test_emergency_detection_mixed_negated_and_positive(self):
        from services.openai_service import MedicalAssistantService

        svc = MedicalAssistantService.__new__(MedicalAssistantService)
        res = svc.detect_emergency("I do not have chest pain, but I have severe bleeding", "English")
        self.assertTrue(res["is_emergency"])
        self.assertEqual(res["emergency_category"], "severe_bleeding")

    def test_chat_api_returns_structured_emergency_fields(self):
        from services.openai_service import MedicalAssistantService

        class EmergencyFakeService(FakeService):
            def detect_emergency(self, message, language_preference="auto"):
                svc = MedicalAssistantService.__new__(MedicalAssistantService)
                return svc.detect_emergency(message, language_preference)

        medi_app.assistant_service = EmergencyFakeService()
        self.register_and_login()
        token = self.get_csrf_token()
        resp = self.client.post(
            "/api/chat",
            headers={"X-CSRF-Token": token},
            json={"message": "मुझे सीने में दर्द हो रहा है", "language": "Hindi", "speak_response": False, "messages": []},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json["is_emergency"])
        self.assertEqual(resp.json["emergency_category"], "heart_attack")
        self.assertEqual(resp.json["emergency_language"], "Hindi")
        self.assertIn("आपातकालीन", resp.json["emergency_message"])
        self.assertIn("safety_notice", resp.json)
        self.assertIn("sections", resp.json)

    def test_medical_assistant_service_chat_completions_success_and_fallback(self):
        from types import SimpleNamespace
        from services.openai_service import MedicalAssistantService

        mock_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kwargs: SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                message=SimpleNamespace(
                                    content='{"language":"English","answer":"Rest well","food_advice":"Warm water","medicines":"Consult doctor","warning_signs":"High fever","when_to_visit_doctor":"After 3 days","follow_up_questions":["Any cough?"]}'
                                )
                            )
                        ]
                    )
                )
            )
        )
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key", "OPENAI_BASE_URL": "http://localhost:11434/v1"}):
            with patch("services.openai_service.OpenAI", return_value=mock_client) as openai_cls:
                svc = MedicalAssistantService()
                openai_cls.assert_called_once_with(api_key="test-key", base_url="http://localhost:11434/v1")

                ok_res = svc.generate_medical_response("I have fever", [], "English", {})
                self.assertFalse(ok_res["is_fallback"])
                self.assertEqual(ok_res["sections"][0]["content"], "Rest well")

                mock_client.chat.completions.create = lambda **kwargs: (_ for _ in ()).throw(RuntimeError("offline"))
                with self.assertRaisesRegex(RuntimeError, "AI provider did not respond"):
                    svc.generate_medical_response("I have fever", [], "English", {})

    def test_medical_assistant_service_empty_chat_response_raises(self):
        from types import SimpleNamespace
        from services.openai_service import MedicalAssistantService

        mock_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kwargs: SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content="   "))]
                    )
                )
            )
        )
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key", "OPENAI_BASE_URL": "http://localhost:11434/v1"}):
            with patch("services.openai_service.OpenAI", return_value=mock_client):
                svc = MedicalAssistantService()
                with self.assertRaisesRegex(RuntimeError, "empty response"):
                    svc.generate_medical_response("I have fever", [], "English", {})

    def test_medical_assistant_service_passes_request_timeout(self):
        from types import SimpleNamespace
        from services.openai_service import MedicalAssistantService

        captured = {}

        def create_completion(**kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"language":"English","answer":"Rest and hydrate","follow_up_questions":[]}' ))]
            )

        mock_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create_completion)
            )
        )
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "test-key",
                "OPENAI_BASE_URL": "http://localhost:11434/v1",
                "OPENAI_REQUEST_TIMEOUT_SECONDS": "23",
            },
        ):
            with patch("services.openai_service.OpenAI", return_value=mock_client):
                svc = MedicalAssistantService()
                result = svc.generate_medical_response("I have fever", [], "English", {})

        self.assertEqual(captured["timeout"], 23.0)
        self.assertFalse(result["is_fallback"])

    def test_frontend_chat_busy_state_has_abort_and_cleanup(self):
        app_root = os.path.dirname(medi_app.__file__)
        js_path = os.path.join(app_root, "static", "js", "app.js")
        with open(js_path, "r", encoding="utf-8") as js_file:
            source = js_file.read()

        self.assertIn("new AbortController()", source)
        self.assertIn("controller.abort()", source)
        self.assertIn("finally", source)
        self.assertIn("setBusy(false,", source)

    def test_chat_provider_exception_returns_502_and_allows_next_request(self):
        class ProviderFailureService(FakeService):
            def generate_medical_response(self, *args, **kwargs):
                raise RuntimeError("provider unavailable")

        self.register_and_login()
        token = self.get_csrf_token()
        original = medi_app.assistant_service
        medi_app.assistant_service = ProviderFailureService()
        try:
            with patch.object(medi_app.knowledge_service, "retrieve_verified_knowledge", return_value={"verified": False, "sources": [], "excerpts": [], "note": ""}):
                failed = self.client.post(
                    "/api/chat",
                    headers={"X-CSRF-Token": token},
                    json={"message": "I have fever", "language": "English"},
                )
                self.assertEqual(failed.status_code, 502)
                self.assertIn("AI provider", failed.json["error"])

                class RecoveredService(FakeService):
                    def generate_medical_response(self, *args, **kwargs):
                        return {
                            "language": "English",
                            "reply": "Drink fluids and rest.",
                            "speech_text": "Drink fluids and rest.",
                            "sections": [{"key": "answer", "title": "Advice", "icon": "Info", "content": "Drink fluids and rest."}],
                            "is_fallback": False,
                            "is_source_grounded": False,
                            "sources": [],
                        }

                medi_app.assistant_service = RecoveredService()
                recovered = self.client.post(
                    "/api/chat",
                    headers={"X-CSRF-Token": token},
                    json={"message": "I still have fever", "language": "English"},
                )
                self.assertEqual(recovered.status_code, 200)
                self.assertIn("Drink fluids", recovered.json["reply"])
        finally:
            medi_app.assistant_service = original

    def test_medical_assistant_service_summary_uses_chat_completions(self):
        from types import SimpleNamespace
        from services.openai_service import MedicalAssistantService

        mock_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kwargs: SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content="Doctor summary ready"))]
                    )
                )
            )
        )
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key", "OPENAI_BASE_URL": ""}):
            with patch("services.openai_service.OpenAI", return_value=mock_client) as openai_cls:
                svc = MedicalAssistantService()
                openai_cls.assert_called_once_with(api_key="test-key", base_url=None)
                summary = svc.generate_visit_summary([{"role": "user", "content": "I have fever"}], {}, "English")
                self.assertEqual(summary, "Doctor summary ready")

    def test_timeline_requires_auth(self):
        self.assertEqual(self.client.get("/timeline", follow_redirects=False).status_code, 302)
        self.assertEqual(self.client.get("/api/timeline").status_code, 401)

    def test_timeline_crud_validation_and_idempotent_migration(self):
        medi_app.init_db()
        self.register_and_login()
        token = self.get_csrf_token()

        page = self.client.get("/timeline")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Sehat Meta Health Timeline", page.data)

        # Create
        create_resp = self.client.post(
            "/api/timeline",
            headers={"X-CSRF-Token": token},
            json={"event_type": "Symptom", "title": "Morning headache", "summary": "Mild pain", "event_date": "2026-12-10"},
        )
        self.assertEqual(create_resp.status_code, 201)
        event_id = create_resp.json["event"]["id"]

        # List + search + filter
        list_resp = self.client.get("/api/timeline?q=headache&type=Symptom")
        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(len(list_resp.json["events"]), 1)

        # Read single
        get_resp = self.client.get(f"/api/timeline/{event_id}")
        self.assertEqual(get_resp.status_code, 200)
        self.assertEqual(get_resp.json["event"]["title"], "Morning headache")

        # Update
        put_resp = self.client.put(
            f"/api/timeline/{event_id}",
            headers={"X-CSRF-Token": token},
            json={"event_type": "Appointment", "title": "Clinic follow-up", "summary": "Dr. Rao", "event_date": "2026-12-11"},
        )
        self.assertEqual(put_resp.status_code, 200)
        self.assertEqual(put_resp.json["event"]["event_type"], "Appointment")

        # Validation errors
        self.assertEqual(self.client.post("/api/timeline", headers={"X-CSRF-Token": token}, json={"event_type": "Invalid", "title": "x", "event_date": "2026-12-10"}).status_code, 400)
        self.assertEqual(self.client.post("/api/timeline", headers={"X-CSRF-Token": token}, json={"event_type": "Symptom", "title": "", "event_date": "2026-12-10"}).status_code, 400)
        self.assertEqual(self.client.post("/api/timeline", headers={"X-CSRF-Token": token}, json={"event_type": "Symptom", "title": "x", "event_date": "not-a-date"}).status_code, 400)
        self.assertEqual(self.client.post("/api/timeline", headers={"X-CSRF-Token": token}, json={"event_type": "Symptom", "title": "x" * 161, "event_date": "2026-12-10"}).status_code, 400)

        # Delete
        del_resp = self.client.delete(f"/api/timeline/{event_id}", headers={"X-CSRF-Token": token})
        self.assertEqual(del_resp.status_code, 200)
        self.assertEqual(self.client.get(f"/api/timeline/{event_id}").status_code, 404)

    def test_timeline_csrf_and_cross_user_isolation(self):
        token = self.get_csrf_token()
        self.client.post("/register", data={"csrf_token": token, "full_name": "User A", "email": "a@example.com", "password": "password123"}, follow_redirects=True)
        self.client.post("/register", data={"csrf_token": token, "full_name": "User B", "email": "b@example.com", "password": "password123"}, follow_redirects=True)

        # User A creates an event (even with spoofed user_id=2)
        self.client.post("/login", data={"csrf_token": token, "email": "a@example.com", "password": "password123"}, follow_redirects=True)
        token_a = self.get_csrf_token()
        self.assertEqual(self.client.post("/api/timeline", json={"event_type": "Symptom", "title": "No CSRF", "event_date": "2026-12-10"}).status_code, 403)
        created = self.client.post(
            "/api/timeline",
            headers={"X-CSRF-Token": token_a},
            json={"user_id": 2, "event_type": "Symptom", "title": "User A Secret", "event_date": "2026-12-10"},
        )
        self.assertEqual(created.status_code, 201)
        event_id = created.json["event"]["id"]

        # Switch to User B
        self.logout()
        token_b = self.get_csrf_token()
        self.client.post("/login", data={"csrf_token": token_b, "email": "b@example.com", "password": "password123"}, follow_redirects=True)
        token_b = self.get_csrf_token()

        self.assertEqual(self.client.get("/api/timeline").json["events"], [])
        self.assertEqual(self.client.get(f"/api/timeline/{event_id}").status_code, 404)
        self.assertEqual(self.client.put(f"/api/timeline/{event_id}", headers={"X-CSRF-Token": token_b}, json={"event_type": "Other", "title": "Hacked", "event_date": "2026-12-10"}).status_code, 404)
        self.assertEqual(self.client.delete(f"/api/timeline/{event_id}", headers={"X-CSRF-Token": token_b}).status_code, 404)

        # SQLi-like search string is safely handled
        sqli = self.client.get("/api/timeline?q=' OR '1'='1")
        self.assertEqual(sqli.status_code, 200)
        self.assertEqual(sqli.json["events"], [])

    def test_report_extraction_zero_ocr_rules(self):
        from services.report_service import NO_OCR_ERROR, ReportExtractionError, ReportService

        svc = ReportService()
        txt = svc.validate_and_extract(b"Hemoglobin: 13.5 g/dL (Ref: 13.0-17.0)", "lab.txt")
        self.assertEqual(txt["file_type"], "txt")
        self.assertIn("13.5 g/dL", txt["extracted_text"])

        # Valid text-based PDF (using pypdf PdfWriter with embedded Helvetica font & text stream)
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        writer = PdfWriter()
        page = writer.add_blank_page(width=300, height=300)
        font_dict = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_dict})
        })
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 10 250 Td (Glucose 105 mg/dL, Delta: -1.5) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
        buf = io.BytesIO()
        writer.write(buf)
        pdf = svc.validate_and_extract(buf.getvalue(), "sugar.pdf")
        self.assertEqual(pdf["file_type"], "pdf")
        self.assertIn("105 mg/dL", pdf["extracted_text"])
        self.assertIn("-1.5", pdf["extracted_text"])

        # Corrupt PDF rejected safely
        with self.assertRaises(ReportExtractionError):
            svc.validate_and_extract(b"%PDF-1.4\ncorrupt-body", "corrupt.pdf")

        # Empty / image-only PDF rejected
        empty_writer = PdfWriter()
        empty_writer.add_blank_page(width=300, height=300)
        empty_buf = io.BytesIO()
        empty_writer.write(empty_buf)
        with self.assertRaises(ReportExtractionError) as ctx:
            svc.validate_and_extract(empty_buf.getvalue(), "scan.pdf")
        self.assertEqual(str(ctx.exception), NO_OCR_ERROR)

        # PNG image rejected
        with self.assertRaises(ReportExtractionError) as ctx2:
            svc.validate_and_extract(b"\x89PNG\r\n\x1a\nfake", "photo.png")
        self.assertEqual(str(ctx2.exception), NO_OCR_ERROR)

        # Oversized rejected
        with self.assertRaises(ReportExtractionError):
            svc.validate_and_extract(b"a" * (10 * 1024 * 1024 + 1), "huge.txt")

    def test_report_upload_analyze_chat_and_isolation(self):
        class ReportFakeService(FakeService):
            def analyze_medical_report(self, extracted_text, language_preference="auto"):
                return {
                    "language": "English",
                    "report_type": "Blood Test",
                    "short_summary": "Hemoglobin is 13.5 g/dL.",
                    "important_findings": ["Hemoglobin 13.5 g/dL"],
                    "out_of_range_values": [],
                    "term_explanations": ["Hemoglobin carries oxygen."],
                    "doctor_questions": ["Is this normal for me?"],
                    "limitations": "Educational only.",
                    "is_fallback": False,
                }

            def answer_report_question(self, extracted_text, question, conversation, language_preference="auto"):
                return {
                    "answer": "Your report lists Hemoglobin as 13.5 g/dL.",
                    "language": "English",
                    "is_fallback": False,
                    "is_emergency": False,
                    "emergency_category": None,
                    "emergency_message": "",
                }

        medi_app.assistant_service = ReportFakeService()
        with tempfile.TemporaryDirectory() as tmp_uploads:
            orig_upload_dir = medi_app.UPLOAD_DIR
            medi_app.UPLOAD_DIR = tmp_uploads
            self.addCleanup(setattr, medi_app, "UPLOAD_DIR", orig_upload_dir)

            self.register_and_login()
            token = self.get_csrf_token()
            self.assertEqual(self.client.get("/reports").status_code, 200)

            up = self.client.post(
                "/api/reports/upload",
                headers={"X-CSRF-Token": token},
                data={"report": (io.BytesIO(b"Hemoglobin: 13.5 g/dL (Ref: 13.0-17.0)"), "cbc.txt")},
                content_type="multipart/form-data",
            )
            self.assertEqual(up.status_code, 201)
            rid = up.json["report"]["id"]

            pdf_up = self.client.post(
                "/api/reports/upload",
                headers={"X-CSRF-Token": token},
                data={"report": (io.BytesIO(self.build_text_pdf()), "lab.pdf")},
                content_type="multipart/form-data",
            )
            self.assertEqual(pdf_up.status_code, 201)
            self.assertEqual(pdf_up.json["report"]["file_type"], "pdf")

            an = self.client.post(f"/api/reports/{rid}/analyze", headers={"X-CSRF-Token": token}, json={"language": "English"})
            self.assertEqual(an.status_code, 200)
            self.assertEqual(an.json["analysis"]["report_type"], "Blood Test")

            ch = self.client.post(f"/api/reports/{rid}/chat", headers={"X-CSRF-Token": token}, json={"question": "What is my hemoglobin?", "language": "English"})
            self.assertEqual(ch.status_code, 200)
            self.assertIn("13.5 g/dL", ch.json["answer"])

            dl = self.client.get(f"/api/reports/{rid}/download")
            self.assertEqual(dl.status_code, 200)
            self.assertIn(b"Hemoglobin", dl.data)
            dl.close()

            self.assertEqual(
                self.client.delete(f"/api/reports/{rid}", headers={"X-CSRF-Token": token}).json["deleted"],
                True,
            )
            self.assertEqual(self.client.get(f"/api/reports/{rid}/download").status_code, 404)

            # Cross-user isolation
            self.logout()
            tok2 = self.get_csrf_token()
            self.client.post("/register", data={"csrf_token": tok2, "full_name": "Other", "email": "other@example.com", "password": "password123"}, follow_redirects=True)
            self.client.post("/login", data={"csrf_token": tok2, "email": "other@example.com", "password": "password123"}, follow_redirects=True)
            self.assertEqual(self.client.get(f"/api/reports/{rid}").status_code, 404)
            self.assertEqual(self.client.delete(f"/api/reports/{rid}", headers={"X-CSRF-Token": self.get_csrf_token()}).status_code, 404)

    def test_knowledge_service_registry_retrieval_and_cache(self):
        from services.knowledge_service import KnowledgeService

        svc = KnowledgeService(
            sources=[
                {"id": "bad", "name": "Bad", "publisher": "Bad", "url": "http://insecure.example.com", "topics": ["fever"]},
                {"id": "who", "name": "WHO Health Topics", "publisher": "WHO", "url": "https://www.who.int/health-topics", "topics": ["fever"]},
            ],
            cache_ttl=60,
        )
        self.assertEqual(len(svc.sources), 1)
        self.assertEqual(svc._fetch_approved_url("https://unapproved.example.com/page"), "")

        html_body = b"<html><body><script>alert(1)</script><p>Fever is a common symptom of infection and dehydration.</p></body></html>"

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n=-1):
                return html_body

        with patch("services.knowledge_service.urllib.request.urlopen", return_value=FakeResp()) as mock_open:
            res1 = svc.retrieve_verified_knowledge("I have a fever")
            self.assertTrue(res1["verified"])
            self.assertEqual(res1["sources"][0]["publisher"], "WHO")
            self.assertNotIn("alert(1)", res1["excerpts"][0])
            self.assertEqual(mock_open.call_count, 1)

            # Cache hit
            res2 = svc.retrieve_verified_knowledge("fever advice")
            self.assertTrue(res2["verified"])
            self.assertEqual(mock_open.call_count, 1)

        # Network failure never fabricates citations
        svc_fail = KnowledgeService()
        with patch("services.knowledge_service.urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            res_fail = svc_fail.retrieve_verified_knowledge("I have a fever")
            self.assertFalse(res_fail["verified"])
            self.assertEqual(res_fail["sources"], [])

    def test_chat_api_includes_source_grounding_fields(self):
        self.register_and_login()
        token = self.get_csrf_token()
        with patch.object(
            medi_app.knowledge_service,
            "retrieve_verified_knowledge",
            return_value={
                "verified": True,
                "sources": [{"publisher": "WHO", "title": "WHO Health Topics", "url": "https://www.who.int/health-topics", "retrieved_at": "2026-12-11"}],
                "excerpts": ["[WHO]: Fever guidance."],
                "note": "",
            },
        ):
            resp = self.client.post(
                "/api/chat",
                headers={"X-CSRF-Token": token},
                json={"message": "I have fever", "language": "English", "speak_response": False, "messages": []},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertIn("is_source_grounded", resp.json)
            self.assertIn("sources", resp.json)

    def test_passport_preview_pdf_generation_and_isolation(self):
        from pypdf import PdfReader

        with tempfile.TemporaryDirectory() as tmp_passports:
            orig_passport_dir = medi_app.PASSPORT_DIR
            medi_app.PASSPORT_DIR = tmp_passports
            self.addCleanup(setattr, medi_app, "PASSPORT_DIR", orig_passport_dir)

            self.assertEqual(self.client.get("/passport", follow_redirects=False).status_code, 302)
            self.register_and_login()
            token = self.get_csrf_token()
            self.assertEqual(self.client.get("/passport").status_code, 200)

            ev1 = self.client.post(
                "/api/timeline",
                headers={"X-CSRF-Token": token},
                json={"event_type": "Symptom", "title": "Included Event", "summary": "Mild", "event_date": "2026-12-10"},
            ).json["event"]
            self.client.post(
                "/api/timeline",
                headers={"X-CSRF-Token": token},
                json={"event_type": "Other", "title": "Excluded Event", "summary": "Skip", "event_date": "2026-12-09"},
            )

            avail = self.client.get("/api/passport/available-records")
            self.assertEqual(avail.status_code, 200)
            self.assertEqual(len(avail.json["timeline_events"]), 2)

            prev = self.client.post(
                "/api/passport/preview",
                headers={"X-CSRF-Token": token},
                json={"event_ids": [ev1["id"]], "report_ids": [], "title": "Cardiology Visit", "reason_for_visit": "Checkup"},
            )
            self.assertEqual(prev.status_code, 200)
            preview = prev.json["preview"]
            self.assertEqual(len(preview["timeline_events"]), 1)
            self.assertEqual(preview["timeline_events"][0]["title"], "Included Event")

            # Edit preview without modifying original timeline record
            preview["title"] = "Edited Cardiology Visit"
            saved = self.client.post("/api/passport", headers={"X-CSRF-Token": token}, json={"passport_content": preview})
            self.assertEqual(saved.status_code, 201)
            pid = saved.json["passport_id"]

            pdf_resp = self.client.post(f"/api/passport/{pid}/pdf", headers={"X-CSRF-Token": token})
            self.assertEqual(pdf_resp.status_code, 200)
            self.assertTrue(pdf_resp.json["pdf_ready"])

            dl_resp = self.client.get(f"/api/passport/{pid}/download")
            self.assertEqual(dl_resp.status_code, 200)
            reader = PdfReader(io.BytesIO(dl_resp.data))
            extracted = "\n".join(p.extract_text() or "" for p in reader.pages)
            self.assertIn("Edited Cardiology Visit", extracted)
            self.assertIn("Included Event", extracted)
            self.assertNotIn("Excluded Event", extracted)
            dl_resp.close()

            # Cross-user isolation
            self.logout()
            tok2 = self.get_csrf_token()
            self.client.post("/register", data={"csrf_token": tok2, "full_name": "Other", "email": "other2@example.com", "password": "password123"}, follow_redirects=True)
            self.client.post("/login", data={"csrf_token": tok2, "email": "other2@example.com", "password": "password123"}, follow_redirects=True)
            self.assertEqual(self.client.get(f"/api/passport/{pid}").status_code, 404)
            self.assertEqual(self.client.get(f"/api/passport/{pid}/download").status_code, 404)

    def test_vault_sharing_export_sessions_and_account_deletion(self):
        import zipfile

        self.assertEqual(self.client.get("/vault", follow_redirects=False).status_code, 302)
        self.register_and_login()
        token = self.get_csrf_token()
        self.assertEqual(self.client.get("/vault").status_code, 200)

        ev1 = self.client.post(
            "/api/timeline",
            headers={"X-CSRF-Token": token},
            json={"event_type": "Symptom", "title": "Shared Event", "summary": "Ok", "event_date": "2026-12-10"},
        ).json["event"]
        self.client.post(
            "/api/timeline",
            headers={"X-CSRF-Token": token},
            json={"event_type": "Other", "title": "Private Event", "summary": "Hidden", "event_date": "2026-12-09"},
        )

        # Create scoped share
        share_resp = self.client.post(
            "/api/vault/shares",
            headers={"X-CSRF-Token": token},
            json={"title": "Doctor Share", "expiry": "24h", "event_ids": [ev1["id"]]},
        )
        self.assertEqual(share_resp.status_code, 201)
        share_url = share_resp.json["share_url"]
        share_id = share_resp.json["share_id"]

        # Raw token is not stored in DB
        raw_token = share_url.rsplit("/", 1)[-1]
        conn = medi_app.get_db_connection()
        stored_hash = conn.execute("SELECT token_hash FROM share_grants WHERE id = ?", (share_id,)).fetchone()[0]
        conn.close()
        self.assertNotEqual(stored_hash, raw_token)

        # Read-only share returns only selected event
        shared_view = self.client.get(share_url)
        self.assertEqual(shared_view.status_code, 200)
        self.assertTrue(shared_view.json["read_only"])
        self.assertEqual(len(shared_view.json["timeline_events"]), 1)
        self.assertEqual(shared_view.json["timeline_events"][0]["title"], "Shared Event")

        # Revoke share immediately blocks access
        rev = self.client.post(f"/api/vault/shares/{share_id}/revoke", headers={"X-CSRF-Token": token})
        self.assertEqual(rev.status_code, 200)
        self.assertEqual(self.client.get(share_url).status_code, 404)

        # Export ZIP excludes password_hash
        exp = self.client.post("/api/vault/export", headers={"X-CSRF-Token": token})
        self.assertEqual(exp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(exp.data), "r") as zf:
            self.assertIn("profile.json", zf.namelist())
            profile_text = zf.read("profile.json").decode("utf-8")
            self.assertNotIn("password_hash", profile_text)

        # Account deletion requires confirmation
        self.assertEqual(self.client.post("/api/vault/delete-account", headers={"X-CSRF-Token": token}, json={"confirm": "NO"}).status_code, 400)
        del_acc = self.client.post("/api/vault/delete-account", headers={"X-CSRF-Token": token}, json={"confirm": "DELETE"})
        self.assertEqual(del_acc.status_code, 200)
        self.assertEqual(self.client.get("/vault", follow_redirects=False).status_code, 302)

    def test_report_upload_database_failure_triggers_compensation(self):
        self.register_and_login()
        token = self.get_csrf_token()
        backend = Mock()
        backend.save_file.return_value = "synthetic.txt"
        backend.delete_file.return_value = True
        real_connection = medi_app.get_db_connection

        class FailingInsertConnection:
            def __init__(self):
                self.inner = real_connection()
            def execute(self, sql, params=()):
                if "INSERT INTO medical_reports" in str(sql):
                    raise RuntimeError("synthetic database failure")
                return self.inner.execute(sql, params)
            def rollback(self):
                return self.inner.rollback()
            def commit(self):
                return self.inner.commit()
            def close(self):
                return self.inner.close()

        with patch.object(medi_app, "get_app_storage", return_value=backend):
            with patch.object(medi_app, "get_db_connection", side_effect=lambda: FailingInsertConnection()):
                response = self.client.post(
                    "/api/reports/upload",
                    headers={"X-CSRF-Token": token},
                    data={"report": (io.BytesIO(b"synthetic report"), "synthetic.txt")},
                    content_type="multipart/form-data",
                )
        self.assertEqual(response.status_code, 500)
        backend.delete_file.assert_called_once()

    def test_passport_generation_database_failure_compensates_new_pdf(self):
        self.register_and_login()
        token = self.get_csrf_token()
        created = self.client.post(
            "/api/passport",
            headers={"X-CSRF-Token": token},
            json={"passport_content": {"title": "Synthetic", "appointment": {}}},
        )
        pid = created.json["passport_id"]
        backend = Mock()
        backend.save_file.return_value = "passport.pdf"
        backend.delete_file.return_value = True
        real_connection = medi_app.get_db_connection
        original = real_connection
        db_calls = {"count": 0}

        class FailingUpdateConnection:
            def __init__(self, inner):
                self.inner = inner
            def execute(self, *args, **kwargs):
                if str(args[0]).strip().upper().startswith("UPDATE DOCTOR_PASSPORTS"):
                    raise RuntimeError("synthetic database failure")
                return self.inner.execute(*args, **kwargs)
            def rollback(self):
                return self.inner.rollback()
            def commit(self):
                return self.inner.commit()
            def close(self):
                return self.inner.close()

        def route_connection():
            db_calls["count"] += 1
            if db_calls["count"] == 1:
                return original()
            return FailingUpdateConnection(original())

        with patch.object(medi_app, "get_app_storage", return_value=backend):
            with patch.object(medi_app, "get_db_connection", side_effect=route_connection):
                response = self.client.post(
                    f"/api/passport/{pid}/pdf",
                    headers={"X-CSRF-Token": token},
                )
        self.assertEqual(response.status_code, 500)
        backend.delete_file.assert_called_once()

    def test_passport_superseded_cleanup_failure_is_recorded(self):
        from services.storage_service import StorageError

        self.register_and_login()
        token = self.get_csrf_token()
        created = self.client.post(
            "/api/passport",
            headers={"X-CSRF-Token": token},
            json={"passport_content": {"title": "Synthetic", "appointment": {}}},
        )
        pid = created.json["passport_id"]
        connection = medi_app.get_db_connection()
        try:
            connection.execute(
                "UPDATE doctor_passports SET pdf_filename = 'old-passport.pdf' WHERE id = ?",
                (pid,),
            )
            connection.commit()
        finally:
            connection.close()
        backend = Mock()
        backend.read_file.return_value = b"old-pdf"
        backend.save_file.return_value = "new-passport.pdf"
        backend.delete_file.side_effect = StorageError("synthetic cleanup failure")
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest_path = os.path.join(tmpdir, "cleanup", "manifest.json")
            with patch.object(medi_app, "ORPHAN_MANIFEST_PATH", manifest_path):
                with patch.object(medi_app, "get_app_storage", return_value=backend):
                    response = self.client.post(
                        f"/api/passport/{pid}/pdf",
                        headers={"X-CSRF-Token": token},
                    )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json["superseded_cleanup_status"],
                "pending_retry",
            )

    def test_account_deletion_partial_storage_failure_is_retryable(self):
        from services.storage_service import StorageError

        self.register_and_login()
        token = self.get_csrf_token()
        backend = Mock()
        backend.delete_user_files.side_effect = [
            None,
            StorageError("passport cleanup failed"),
            None,
            None,
        ]
        with patch.object(medi_app, "get_app_storage", return_value=backend):
            failed = self.client.post(
                "/api/vault/delete-account",
                headers={"X-CSRF-Token": token},
                json={"confirm": "DELETE"},
            )
            self.assertEqual(failed.status_code, 500)
            self.assertEqual(self.client.get("/vault").status_code, 200)

            retried = self.client.post(
                "/api/vault/delete-account",
                headers={"X-CSRF-Token": token},
                json={"confirm": "DELETE"},
            )
            self.assertEqual(retried.status_code, 200)
        self.assertEqual(self.client.get("/vault", follow_redirects=False).status_code, 302)

    def test_ai_quality_service_rules_and_fallback(self):
        from services.ai_quality_service import AIQualityService

        svc = AIQualityService()
        # Grounded & safe
        txt, res = svc.evaluate_response(
            "Rest and drink fluids. Consult a doctor if fever persists.",
            is_source_grounded=True,
            sources=[{"url": "https://www.who.int/health-topics"}],
        )
        self.assertEqual(res["overall_status"], "passed")

        # Unsafe prescription/diagnosis blocked
        blocked_txt, blocked_res = svc.evaluate_response("You definitely have pneumonia. Take 500mg amoxicillin.")
        self.assertEqual(blocked_res["overall_status"], "blocked")
        self.assertNotIn("500mg", blocked_txt)

        # Overconfident
        _, over_res = svc.evaluate_response("This is a guaranteed cure for every headache.")
        self.assertEqual(over_res["uncertainty_status"], "overconfident")

        # Incomplete
        _, inc_res = svc.evaluate_response("Drink water.")
        self.assertEqual(inc_res["overall_status"], "needs_revision")

        # Evaluation failure
        with patch.object(svc, "check_medical_safety", side_effect=RuntimeError("boom")):
            _, err_res = svc.evaluate_response("Normal response text here.")
            self.assertEqual(err_res["overall_status"], "evaluation_unavailable")

    def test_quality_monitor_dashboard_and_isolation(self):
        self.assertEqual(self.client.get("/quality-monitor", follow_redirects=False).status_code, 302)
        self.register_and_login()
        token = self.get_csrf_token()
        self.assertEqual(self.client.get("/quality-monitor").status_code, 200)

        chat_resp = self.client.post(
            "/api/chat",
            headers={"X-CSRF-Token": token},
            json={"message": "I have a mild fever", "language": "English", "speak_response": False, "messages": []},
        )
        self.assertEqual(chat_resp.status_code, 200)
        self.assertIn("quality", chat_resp.json)

        ov = self.client.get("/api/quality/overview")
        self.assertEqual(ov.status_code, 200)
        self.assertEqual(ov.json["counts"]["total"], 1)

        # Cross-user isolation
        self.logout()
        tok2 = self.get_csrf_token()
        self.client.post("/register", data={"csrf_token": tok2, "full_name": "User B", "email": "b_qual@example.com", "password": "password123"}, follow_redirects=True)
        self.client.post("/login", data={"csrf_token": tok2, "email": "b_qual@example.com", "password": "password123"}, follow_redirects=True)
        ov_b = self.client.get("/api/quality/overview")
        self.assertEqual(ov_b.json["counts"]["total"], 0)

    def test_plain_text_and_distinct_questions_preserved(self):
        from types import SimpleNamespace
        from services.openai_service import MedicalAssistantService

        questions_and_replies = [
            ("What is diabetes?", "Diabetes is a condition affecting blood sugar regulation.", "English"),
            ("Explain how the human heart works.", "The heart pumps blood through four chambers.", "English"),
            ("What are some healthy sleep habits?", "Keep a consistent sleep schedule and limit screens.", "English"),
            ("What is the capital of France?", "The capital of France is Paris.", "English"),
            ("मधुमेह क्या है?", "मधुमेह रक्त शर्करा से जुड़ी एक स्थिति है।", "Hindi"),
        ]

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key", "OPENAI_BASE_URL": "http://localhost:11434/v1"}):
            with patch("services.openai_service.OpenAI") as openai_cls:
                svc = MedicalAssistantService()
                answers = []
                for q, expected_reply, lang in questions_and_replies:
                    openai_cls.return_value.chat.completions.create.return_value = SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content=expected_reply))]
                    )
                    res = svc.generate_medical_response(q, [], lang, {})
                    self.assertFalse(res["is_fallback"])
                    self.assertFalse(res["is_source_grounded"])
                    self.assertEqual(res["sources"], [])
                    self.assertIn(expected_reply, res["reply"])
                    answers.append(res["reply"])
                self.assertEqual(len(set(answers)), len(questions_and_replies))

                # Empty provider response must be surfaced as an error
                openai_cls.return_value.chat.completions.create.return_value = SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="   "))]
                )
                with self.assertRaisesRegex(RuntimeError, "empty response"):
                    svc.generate_medical_response("What is diabetes?", [], "English", {})

    def test_fhir_export_import_preview_confirm_duplicates_and_isolation(self):
        import json as _json

        self.assertEqual(self.client.get("/interoperability", follow_redirects=False).status_code, 302)
        self.register_and_login()
        token = self.get_csrf_token()
        self.assertEqual(self.client.get("/interoperability").status_code, 200)

        # Create Symptom + Health Note
        self.client.post("/api/timeline", headers={"X-CSRF-Token": token}, json={"event_type": "Symptom", "title": "Mild fever", "event_date": "2026-12-10"})
        self.client.post("/api/timeline", headers={"X-CSRF-Token": token}, json={"event_type": "Health Note", "title": "Generic note", "event_date": "2026-12-10"})

        # Export
        exp = self.client.post("/api/fhir/export", headers={"X-CSRF-Token": token})
        self.assertEqual(exp.status_code, 200)
        bundle = exp.json["bundle"]
        self.assertEqual(bundle["resourceType"], "Bundle")
        self.assertEqual(bundle["type"], "collection")
        self.assertEqual(exp.json["summary"]["included_count"], 1)
        self.assertEqual(exp.json["summary"]["excluded_count"], 1)
        self.assertNotIn("password_hash", _json.dumps(bundle))

        # Malformed JSON & unsafe attachment URL rejected
        self.assertEqual(self.client.post("/api/fhir/import/preview", headers={"X-CSRF-Token": token}, data=b"{bad", content_type="application/json").status_code, 400)
        unsafe_bundle = _json.dumps({
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [{"resource": {"resourceType": "DocumentReference", "id": "d1", "content": [{"attachment": {"url": "http://insecure.example.com/a.pdf"}}]}}],
        }).encode("utf-8")
        self.assertEqual(self.client.post("/api/fhir/import/preview", headers={"X-CSRF-Token": token}, data=unsafe_bundle, content_type="application/json").status_code, 400)

        # Valid Bundle preview -> cancel -> preview -> confirm -> duplicate check
        valid_bundle = _json.dumps({
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [
                {"resource": {"resourceType": "Condition", "id": "ext-cond-1", "code": {"text": "Seasonal allergy"}, "onsetDateTime": "2026-12-10"}},
                {"resource": {"resourceType": "Observation", "id": "ext-obs-1", "code": {"text": "Body temperature"}, "valueQuantity": {"value": 98.6, "unit": "F"}, "effectiveDateTime": "2026-12-10"}},
                {"resource": {"resourceType": "DiagnosticReport", "id": "ext-dr-1"}},
            ],
        }).encode("utf-8")

        p1 = self.client.post("/api/fhir/import/preview", headers={"X-CSRF-Token": token}, data=valid_bundle, content_type="application/json")
        self.assertEqual(p1.status_code, 200)
        pid1 = p1.json["preview_id"]
        self.assertEqual(p1.json["preview"]["counts"]["importable"], 2)
        self.assertEqual(p1.json["preview"]["counts"]["unsupported"], 1)
        self.assertEqual(self.client.delete(f"/api/fhir/import/preview/{pid1}", headers={"X-CSRF-Token": token}).status_code, 200)

        p2 = self.client.post("/api/fhir/import/preview", headers={"X-CSRF-Token": token}, data=valid_bundle, content_type="application/json")
        pid2 = p2.json["preview_id"]

        # Cross-user cannot confirm User A's preview
        self.logout()
        tok2 = self.get_csrf_token()
        self.client.post("/register", data={"csrf_token": tok2, "full_name": "User B", "email": "b_fhir@example.com", "password": "password123"}, follow_redirects=True)
        self.client.post("/login", data={"csrf_token": tok2, "email": "b_fhir@example.com", "password": "password123"}, follow_redirects=True)
        self.assertEqual(self.client.post("/api/fhir/import/confirm", headers={"X-CSRF-Token": self.get_csrf_token()}, json={"preview_id": pid2, "confirm": True}).status_code, 404)

        # Switch back to User A and confirm
        self.logout()
        tok_a = self.get_csrf_token()
        self.client.post("/login", data={"csrf_token": tok_a, "email": "test@example.com", "password": "password123"}, follow_redirects=True)
        tok_a = self.get_csrf_token()
        conf = self.client.post("/api/fhir/import/confirm", headers={"X-CSRF-Token": tok_a}, json={"preview_id": pid2, "confirm": True})
        self.assertEqual(conf.status_code, 200)
        self.assertEqual(conf.json["imported_count"], 2)

        # Re-importing same bundle detects duplicates
        p3 = self.client.post("/api/fhir/import/preview", headers={"X-CSRF-Token": tok_a}, data=valid_bundle, content_type="application/json")
        self.assertEqual(p3.json["preview"]["counts"]["duplicates"], 2)
        self.assertEqual(p3.json["preview"]["counts"]["importable"], 0)

    def test_sehat_meta_branding_and_auth_ui(self):
        login_page = self.client.get("/login")
        self.assertEqual(login_page.status_code, 200)
        self.assertIn(b"Sehat Meta", login_page.data)
        self.assertIn(b"data-toggle-password", login_page.data)

        reg_page = self.client.get("/register")
        self.assertEqual(reg_page.status_code, 200)
        self.assertIn(b"Sehat Meta", reg_page.data)
        self.assertIn(b"data-toggle-password", reg_page.data)

    def test_db_service_postgres_translation_and_migration_guard(self):
        from services.db_service import CompatConnection, get_schema_statements, is_postgres_url
        from scripts.migrate_sqlite_to_postgres import ORDERED_TABLES, migrate_sqlite_to_postgres

        self.assertFalse(is_postgres_url(""))
        self.assertTrue(is_postgres_url("postgresql://user:pass@localhost:5432/sehat_meta"))
        self.assertEqual(len(ORDERED_TABLES), 15)
        pg_stmts = get_schema_statements(is_postgres=True)
        self.assertTrue(any("SERIAL PRIMARY KEY" in s for s in pg_stmts))

        # Mocked psycopg2 cursor verifying ? -> %s and RETURNING id
        executed = []

        class FakePgCur:
            rowcount = 1

            def execute(self, sql, params):
                executed.append((sql, params))

            def fetchone(self):
                return {"id": 42}

        class FakePgConn:
            def cursor(self):
                return FakePgCur()

            def commit(self):
                pass

        compat = CompatConnection(FakePgConn(), is_postgres=True)
        cur = compat.execute("INSERT INTO users (full_name, email, password_hash) VALUES (?, ?, ?)", ("A", "a@b.com", "h"))
        self.assertEqual(cur.lastrowid, 42)
        self.assertIn("%s", executed[0][0])
        self.assertIn("RETURNING id", executed[0][0])

        # Refuse migrating directly from live medi_ai.db
        with self.assertRaises(ValueError):
            migrate_sqlite_to_postgres("medi_ai.db", "postgresql://user:pass@localhost:5432/sehat_meta")


if __name__ == "__main__":
    unittest.main()
