import base64
import hashlib
import hmac
import io
import json
import logging
import os
import secrets
import sqlite3
import tempfile
import uuid
import urllib.parse
import zipfile
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any, Optional

from dotenv import load_dotenv
from flask import Flask, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from services.ai_quality_service import AIQualityService
from services.db_service import get_schema_statements, is_postgres_url, open_db_connection
from services.fhir_service import MAX_FHIR_IMPORT_BYTES, FhirService, FhirValidationError
from services.knowledge_service import KnowledgeService
from services.location_service import LocationInsightService
from services.openai_service import MedicalAssistantService
from services.passport_service import PassportService
from services.report_service import MAX_REPORT_BYTES, ReportExtractionError, ReportService
from services.storage_service import StorageError, get_storage_backend
from services.orphan_cleanup_service import OrphanCleanupManifest
from services.config_service import ProductionConfigError, validate_production_config

_external_app_env = os.getenv("APP_ENV")
_external_flask_env = os.getenv("FLASK_ENV")
if (
    _external_app_env
    and _external_flask_env
    and _external_app_env.strip().lower() != _external_flask_env.strip().lower()
):
    raise RuntimeError("APP_ENV and FLASK_ENV must match when both are set.")

_external_runtime_env = (_external_app_env or _external_flask_env or "").strip().lower()
if _external_runtime_env != "production":
    load_dotenv()

APP_ENV = (os.getenv("APP_ENV") or os.getenv("FLASK_ENV") or "development").strip().lower()
if APP_ENV not in {"development", "test", "production"}:
    raise RuntimeError("APP_ENV must be development, test, or production.")
if APP_ENV == "production" and _external_runtime_env != "production":
    raise RuntimeError("APP_ENV=production must be set in the process environment.")
if APP_ENV == "production":
    try:
        PRODUCTION_CONFIG = validate_production_config()
    except ProductionConfigError as exc:
        raise RuntimeError(str(exc)) from exc

MAX_REQUEST_BYTES = 26 * 1024 * 1024

app = Flask(__name__)


def resolve_secret_key(environment: Optional[str] = None) -> str:
    configured = os.getenv("FLASK_SECRET_KEY", "").strip()
    env_name = (environment or APP_ENV).strip().lower()
    if env_name not in {"development", "test", "production"}:
        raise RuntimeError("APP_ENV must be development, test, or production.")
    if env_name == "production":
        if len(configured.encode("utf-8")) < 32:
            raise RuntimeError("FLASK_SECRET_KEY must contain at least 32 bytes in production.")
        return configured
    return configured or secrets.token_hex(32)


app.secret_key = resolve_secret_key()
if APP_ENV == "production" and os.getenv("TRUST_PROXY_HEADERS", "false").strip().lower() in {"1","true","yes","on"}:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
app.config.update(
    APP_ENV=APP_ENV,
    DEBUG=False,
    MAX_CONTENT_LENGTH=MAX_REQUEST_BYTES,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=APP_ENV == "production",
    TEMPLATES_AUTO_RELOAD=APP_ENV != "production",
)


def log_application_exception(message: str) -> None:
    if app.config["APP_ENV"] == "production":
        app.logger.error(message)
    else:
        app.logger.exception(message)


assistant_service: Optional[MedicalAssistantService] = None
location_service = LocationInsightService()
report_service = ReportService()
knowledge_service = KnowledgeService()
passport_service = PassportService()
ai_quality_service = AIQualityService()
fhir_service = FhirService()
DATABASE_PATH = os.path.join(os.path.dirname(__file__), "medi_ai.db")
UPLOAD_DIR = os.path.join(os.path.dirname(__file__), "instance", "uploads")
PASSPORT_DIR = os.path.join(os.path.dirname(__file__), "instance", "passports")
_storage_backend = None
_storage_backend_signature = None
ORPHAN_MANIFEST_PATH = os.path.join(
    os.path.dirname(__file__), "instance", "cleanup", "orphan_cleanup.json"
)


def record_orphan_cleanup(backend_name: str, user_id: int, category: str, filename: str, reason: str) -> None:
    try:
        OrphanCleanupManifest(ORPHAN_MANIFEST_PATH).record(
            backend_name, user_id, category, filename, reason
        )
    except Exception:
        log_application_exception("Failed to record orphan cleanup manifest")


def get_app_storage():
    global _storage_backend, _storage_backend_signature
    backend_name = (os.getenv("STORAGE_BACKEND", "local").strip().lower() or "local")
    bucket_name = os.getenv("GCS_BUCKET_NAME", "").strip()
    signature = (backend_name, bucket_name, UPLOAD_DIR, PASSPORT_DIR)
    if _storage_backend is None or _storage_backend_signature != signature:
        _storage_backend = get_storage_backend(UPLOAD_DIR, PASSPORT_DIR)
        _storage_backend_signature = signature
    return _storage_backend


def get_assistant_service() -> MedicalAssistantService:
    global assistant_service
    if APP_ENV == "production" and os.getenv("AI_PROVIDER_ENABLED", "false").strip().lower() not in {"1","true","yes","on"}:
        raise RuntimeError("External AI provider is disabled.")
    if assistant_service is None:
        assistant_service = MedicalAssistantService()
    return assistant_service


def _safe_messages(payload: Any) -> list[dict[str, str]]:
    if not isinstance(payload, list):
        return []

    sanitized_messages: list[dict[str, str]] = []
    for item in payload[-8:]:
        if not isinstance(item, dict):
            continue

        role = item.get("role")
        content = item.get("content")
        if role not in {"user", "assistant"} or not isinstance(content, str):
            continue

        cleaned_content = content.strip()
        if not cleaned_content:
            continue

        sanitized_messages.append({"role": role, "content": cleaned_content[:4000]})

    return sanitized_messages


def _safe_text(value: Any, max_length: int = 1000) -> str:
    if value is None:
        return ""
    return str(value).strip()[:max_length]


def sanitize_external_url(raw_url: Any) -> str:
    if not isinstance(raw_url, str):
        return ""
    candidate = raw_url.strip()
    if not candidate:
        return ""
    parsed = urllib.parse.urlsplit(candidate)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    if parsed.username or parsed.password:
        return ""
    return candidate


def get_db_connection():
    return open_db_connection(DATABASE_PATH)


def init_db() -> None:
    connection = get_db_connection()
    try:
        for stmt in get_schema_statements(is_postgres=is_postgres_url()):
            connection.execute(stmt)
        connection.commit()
    finally:
        connection.close()


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def log_security_event(user_id: Optional[int], event_type: str, status: str, details: str = "") -> None:
    connection = get_db_connection()
    try:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        connection.execute(
            "INSERT INTO security_audit_logs (user_id, event_type, status, details, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, event_type[:60], status[:20], details[:200], now_iso),
        )
        connection.commit()
    except Exception:
        log_application_exception("Failed to write security audit log")
    finally:
        connection.close()


def current_user() -> Optional[sqlite3.Row]:
    user_id = session.get("user_id")
    if not user_id:
        return None

    raw_sid = session.get("sid")
    connection = get_db_connection()
    try:
        if raw_sid:
            sid_hash = _hash_token(raw_sid)
            sess_row = connection.execute(
                "SELECT id, revoked_at FROM user_sessions WHERE session_token_hash = ? AND user_id = ?",
                (sid_hash, user_id),
            ).fetchone()
            if not sess_row or sess_row["revoked_at"] is not None:
                session.clear()
                return None
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            connection.execute("UPDATE user_sessions SET last_active_at = ? WHERE id = ?", (now_iso, sess_row["id"]))
            connection.commit()

        return connection.execute(
            "SELECT id, full_name, email, location FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    finally:
        connection.close()


_initialized_db_path: Optional[str] = None


def ensure_db_initialized() -> None:
    global _initialized_db_path
    if _initialized_db_path != DATABASE_PATH:
        if APP_ENV == "production":
            raise RuntimeError("Database migrations must be run separately in production.")
        init_db()
        _initialized_db_path = DATABASE_PATH


@app.after_request
def add_no_cache_headers(response):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    )
    return response


@app.errorhandler(RequestEntityTooLarge)
def handle_request_entity_too_large(_error):
    message = f"Request is too large. Maximum request size is {MAX_REQUEST_BYTES // (1024 * 1024)} MiB."
    if request.path.startswith("/api/"):
        return jsonify({"error": message}), 413
    return message, 413


@app.errorhandler(Exception)
def handle_unexpected_error(error):
    if isinstance(error, HTTPException):
        return error

    if app.config["APP_ENV"] == "production":
        app.logger.error("Unhandled request error")
    else:
        log_application_exception("Unhandled request error")

    if request.path.startswith("/api/"):
        return jsonify({"error": "An internal error occurred."}), 500
    return "An internal error occurred.", 500


def get_csrf_token() -> str:
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


@app.context_processor
def inject_csrf_token():
    return {"csrf_token": get_csrf_token}


@app.before_request
def verify_csrf_token():
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return None
    if app.config.get("CSRF_ENABLED", True) is False:
        return None

    expected = session.get("_csrf_token", "")
    provided = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
    if not expected or not provided or not hmac.compare_digest(expected, provided):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Invalid or missing CSRF token."}), 403
        flash("Security token expired or missing. Please try again.", "error")
        return redirect(request.referrer or url_for("login_page")), 403
    return None


@app.before_request
def normalize_loopback_host():
    ensure_db_initialized()
    host = request.host.split(":")[0].strip().lower()
    if host == "127.0.0.0":
        port = request.host.split(":")[1] if ":" in request.host else os.getenv("PORT", "5000")
        return redirect(f"http://localhost:{port}{request.full_path.rstrip('?')}", code=302)


def login_required(view_func):
    @wraps(view_func)
    def wrapped_view(*args, **kwargs):
        user = current_user()
        if user is None:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required."}), 401
            flash("Please log in to continue.", "error")
            return redirect(url_for("login_page"))
        return view_func(*args, **kwargs)

    return wrapped_view


@app.get("/")
@login_required
def index() -> str:
    user = current_user()
    dashboard_counts = {
        "timeline": 0,
        "reports": 0,
        "shares": 0,
        "quality": 0,
    }
    if user:
        connection = get_db_connection()
        try:
            dashboard_counts["timeline"] = connection.execute(
                "SELECT COUNT(*) FROM health_events WHERE user_id = ?", (user["id"],)
            ).fetchone()[0]
            dashboard_counts["reports"] = connection.execute(
                "SELECT COUNT(*) FROM medical_reports WHERE user_id = ?", (user["id"],)
            ).fetchone()[0]
            dashboard_counts["shares"] = connection.execute(
                "SELECT COUNT(*) FROM share_grants WHERE user_id = ? AND revoked_at IS NULL", (user["id"],)
            ).fetchone()[0]
            dashboard_counts["quality"] = connection.execute(
                "SELECT COUNT(*) FROM ai_quality_events WHERE user_id = ?", (user["id"],)
            ).fetchone()[0]
        finally:
            connection.close()
    return render_template(
        "index.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
        dashboard_counts=dashboard_counts,
    )


@app.get("/about")
@login_required
def about() -> str:
    return render_template(
        "about.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
    )


@app.get("/emergency")
@login_required
def emergency() -> str:
    return render_template(
        "emergency.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
    )


@app.get("/summary")
@login_required
def summary_page() -> str:
    return render_template(
        "summary.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
    )


ALLOWED_TIMELINE_TYPES = ("Symptom", "Appointment", "Medication", "Health Note", "Other")


def _validate_timeline_payload(data: Any) -> tuple[Optional[dict[str, str]], Optional[str]]:
    if not isinstance(data, dict):
        return None, "Invalid request payload."
    event_type = _safe_text(data.get("event_type"), 40)
    if event_type not in ALLOWED_TIMELINE_TYPES:
        return None, "Unsupported event category."
    title = _safe_text(data.get("title"), 161)
    if not title:
        return None, "Event title is required."
    if len(title) > 160:
        return None, "Event title must be 160 characters or fewer."
    summary = _safe_text(data.get("summary"), 2001)
    if len(summary) > 2000:
        return None, "Event summary must be 2000 characters or fewer."
    event_date = _safe_text(data.get("event_date"), 20)
    try:
        datetime.strptime(event_date, "%Y-%m-%d")
    except ValueError:
        return None, "Valid event date (YYYY-MM-DD) is required."
    return {
        "event_type": event_type,
        "title": title,
        "summary": summary,
        "event_date": event_date,
    }, None


def _serialize_timeline_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "event_type": row["event_type"],
        "title": row["title"],
        "summary": row["summary"],
        "event_date": row["event_date"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@app.get("/timeline")
@login_required
def timeline_page() -> str:
    return render_template(
        "timeline.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
        event_types=ALLOWED_TIMELINE_TYPES,
    )


@app.get("/api/timeline")
@login_required
def list_timeline_events():
    user = current_user()
    query_text = _safe_text(request.args.get("q"), 120).lower()
    event_type = _safe_text(request.args.get("type"), 40)
    sort_dir = "ASC" if request.args.get("sort") == "asc" else "DESC"

    sql = (
        "SELECT id, event_type, title, summary, event_date, created_at, updated_at "
        "FROM health_events WHERE user_id = ?"
    )
    params: list[Any] = [user["id"]]
    if event_type and event_type in ALLOWED_TIMELINE_TYPES:
        sql += " AND event_type = ?"
        params.append(event_type)
    if query_text:
        sql += " AND (LOWER(title) LIKE ? OR LOWER(summary) LIKE ?)"
        like_term = f"%{query_text}%"
        params.extend([like_term, like_term])
    sql += f" ORDER BY event_date {sort_dir}, id {sort_dir}"

    connection = get_db_connection()
    try:
        rows = connection.execute(sql, params).fetchall()
        return jsonify({"events": [_serialize_timeline_row(row) for row in rows]})
    except Exception:
        log_application_exception("Failed to list timeline events")
        return jsonify({"error": "Unable to load timeline events right now."}), 500
    finally:
        connection.close()


@app.post("/api/timeline")
@login_required
def create_timeline_event():
    user = current_user()
    data = request.get_json(silent=True)
    cleaned, err = _validate_timeline_payload(data)
    if err:
        return jsonify({"error": err}), 400

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        cursor = connection.execute(
            """
            INSERT INTO health_events (user_id, event_type, title, summary, event_date, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user["id"],
                cleaned["event_type"],
                cleaned["title"],
                cleaned["summary"],
                cleaned["event_date"],
                now_iso,
                now_iso,
            ),
        )
        connection.commit()
        row = connection.execute(
            "SELECT id, event_type, title, summary, event_date, created_at, updated_at FROM health_events WHERE id = ? AND user_id = ?",
            (cursor.lastrowid, user["id"]),
        ).fetchone()
        return jsonify({"event": _serialize_timeline_row(row)}), 201
    except Exception:
        connection.rollback()
        log_application_exception("Failed to create timeline event")
        return jsonify({"error": "Unable to save timeline event right now."}), 500
    finally:
        connection.close()


@app.get("/api/timeline/<int:event_id>")
@login_required
def get_timeline_event(event_id: int):
    user = current_user()
    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT id, event_type, title, summary, event_date, created_at, updated_at FROM health_events WHERE id = ? AND user_id = ?",
            (event_id, user["id"]),
        ).fetchone()
        if not row:
            return jsonify({"error": "Timeline event not found."}), 404
        return jsonify({"event": _serialize_timeline_row(row)})
    except Exception:
        log_application_exception("Failed to fetch timeline event")
        return jsonify({"error": "Unable to load timeline event right now."}), 500
    finally:
        connection.close()


@app.put("/api/timeline/<int:event_id>")
@login_required
def update_timeline_event(event_id: int):
    user = current_user()
    data = request.get_json(silent=True)
    cleaned, err = _validate_timeline_payload(data)
    if err:
        return jsonify({"error": err}), 400

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        cursor = connection.execute(
            """
            UPDATE health_events
            SET event_type = ?, title = ?, summary = ?, event_date = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                cleaned["event_type"],
                cleaned["title"],
                cleaned["summary"],
                cleaned["event_date"],
                now_iso,
                event_id,
                user["id"],
            ),
        )
        connection.commit()
        if cursor.rowcount == 0:
            return jsonify({"error": "Timeline event not found."}), 404
        row = connection.execute(
            "SELECT id, event_type, title, summary, event_date, created_at, updated_at FROM health_events WHERE id = ? AND user_id = ?",
            (event_id, user["id"]),
        ).fetchone()
        return jsonify({"event": _serialize_timeline_row(row)})
    except Exception:
        connection.rollback()
        log_application_exception("Failed to update timeline event")
        return jsonify({"error": "Unable to update timeline event right now."}), 500
    finally:
        connection.close()


@app.delete("/api/timeline/<int:event_id>")
@login_required
def delete_timeline_event(event_id: int):
    user = current_user()
    connection = get_db_connection()
    try:
        cursor = connection.execute(
            "DELETE FROM health_events WHERE id = ? AND user_id = ?",
            (event_id, user["id"]),
        )
        connection.commit()
        if cursor.rowcount == 0:
            return jsonify({"error": "Timeline event not found."}), 404
        return jsonify({"deleted": True, "id": event_id})
    except Exception:
        connection.rollback()
        log_application_exception("Failed to delete timeline event")
        return jsonify({"error": "Unable to delete timeline event right now."}), 500
    finally:
        connection.close()


@app.get("/login")
def login_page() -> str:
    return render_template(
        "login.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
    )


@app.post("/login")
def login():
    email = _safe_text(request.form.get("email"), 180).lower()
    password = request.form.get("password", "")
    if not email or not password:
        flash("Email and password are required.", "error")
        return redirect(url_for("login_page"))

    connection = get_db_connection()
    try:
        user = connection.execute(
            "SELECT id, full_name, email, password_hash, location FROM users WHERE email = ?",
            (email,),
        ).fetchone()
    finally:
        connection.close()

    if not user or not check_password_hash(user["password_hash"], password):
        log_security_event(user["id"] if user else None, "login_failed", "failure", "Invalid credentials")
        flash("Invalid email or password.", "error")
        return redirect(url_for("login_page"))

    raw_sid = secrets.token_urlsafe(32)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn_sess = get_db_connection()
    try:
        conn_sess.execute(
            "INSERT INTO user_sessions (user_id, session_token_hash, user_agent, created_at, last_active_at) VALUES (?, ?, ?, ?, ?)",
            (user["id"], _hash_token(raw_sid), _safe_text(request.headers.get("User-Agent"), 160), now_iso, now_iso),
        )
        conn_sess.commit()
    finally:
        conn_sess.close()

    session["user_id"] = user["id"]
    session["sid"] = raw_sid
    log_security_event(user["id"], "login", "success", "Authenticated session created")
    flash("Logged in successfully.", "success")
    return redirect(url_for("index"))


@app.get("/register")
def register_page() -> str:
    return render_template(
        "register.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
    )


@app.post("/register")
def register():
    full_name = _safe_text(request.form.get("full_name"), 120)
    email = _safe_text(request.form.get("email"), 180).lower()
    password = request.form.get("password", "")
    location = _safe_text(request.form.get("location"), 180)
    if not full_name or not email or not password:
        flash("Name, email, and password are required.", "error")
        return redirect(url_for("register_page"))

    connection = get_db_connection()
    try:
        connection.execute(
            "INSERT INTO users (full_name, email, password_hash, location) VALUES (?, ?, ?, ?)",
            (full_name, email, generate_password_hash(password), location),
        )
        connection.commit()
    except sqlite3.IntegrityError:
        flash("This email is already registered.", "error")
        return redirect(url_for("register_page"))
    finally:
        connection.close()

    flash("Registration complete. Please log in.", "success")
    return redirect(url_for("login_page"))


@app.post("/logout")
@login_required
def logout():
    user = current_user()
    raw_sid = session.get("sid")
    if user and raw_sid:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn = get_db_connection()
        try:
            conn.execute(
                "UPDATE user_sessions SET revoked_at = ? WHERE session_token_hash = ? AND user_id = ?",
                (now_iso, _hash_token(raw_sid), user["id"]),
            )
            conn.commit()
        finally:
            conn.close()
    if user:
        log_security_event(user["id"], "logout", "success", "User logged out")
    session.clear()
    flash("Logged out successfully.", "success")
    return redirect(url_for("index"))


@app.get("/hospital-finder")
@login_required
def hospital_finder() -> str:
    location = _safe_text(request.args.get("location"), 180)
    symptoms = _safe_text(request.args.get("symptoms"), 500)
    specialty = _safe_text(request.args.get("specialty"), 120)
    insights = location_service.search_healthcare(location, symptoms or specialty)
    if isinstance(insights, dict):
        for place in insights.get("places") or []:
            if isinstance(place, dict):
                place["website"] = sanitize_external_url(place.get("website"))
    map_query = insights["map_query"] if insights["center"] else (location or "hospital near me")
    return render_template(
        "hospital_finder.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
        location=location,
        symptoms=symptoms,
        specialty=specialty,
        map_query=map_query,
        healthcare=insights,
    )


@app.get("/weather")
@login_required
def weather_page() -> str:
    location = _safe_text(request.args.get("location"), 180)
    weather = location_service.get_weather(location)
    weather_precautions = location_service.build_weather_precautions(weather)
    return render_template(
        "weather.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
        location=location,
        weather=weather,
        weather_precautions=weather_precautions,
    )


@app.get("/location-safety")
@login_required
def location_safety() -> str:
    location = _safe_text(request.args.get("locality"), 180) or _safe_text(request.args.get("location"), 180)
    return redirect(url_for("weather_page", location=location))


@app.get("/reports")
@login_required
def reports_page() -> str:
    return render_template(
        "reports.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
    )


def _serialize_report_row(row: sqlite3.Row, include_text: bool = False) -> dict[str, Any]:
    payload = {
        "id": row["id"],
        "original_filename": row["original_filename"],
        "file_type": row["file_type"],
        "file_size": row["file_size"],
        "extraction_status": row["extraction_status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if include_text:
        payload["extracted_text"] = row["extracted_text"]
    return payload


@app.get("/api/reports")
@login_required
def list_reports():
    user = current_user()
    connection = get_db_connection()
    try:
        rows = connection.execute(
            "SELECT id, original_filename, file_type, file_size, extraction_status, created_at, updated_at "
            "FROM medical_reports WHERE user_id = ? ORDER BY created_at DESC, id DESC",
            (user["id"],),
        ).fetchall()
        return jsonify({"reports": [_serialize_report_row(r) for r in rows]})
    except Exception:
        log_application_exception("Failed to list reports")
        return jsonify({"error": "Unable to load reports right now."}), 500
    finally:
        connection.close()


@app.post("/api/reports/upload")
@login_required
def upload_report():
    user = current_user()
    uploaded = request.files.get("report")
    if not uploaded or not uploaded.filename:
        return jsonify({"error": "Please select a PDF or TXT report file."}), 400

    original_name = os.path.basename(uploaded.filename)[:180] or "report"
    try:
        file_bytes = uploaded.stream.read(MAX_REPORT_BYTES + 1)
    finally:
        uploaded.close()
    if len(file_bytes) > MAX_REPORT_BYTES:
        return jsonify({"error": "File exceeds the 10 MB maximum upload size."}), 413
    try:
        extracted = report_service.validate_and_extract(file_bytes, original_name)
    except ReportExtractionError as exc:
        return jsonify({"error": str(exc)}), 400

    stored_filename = f"{uuid.uuid4().hex}.{extracted['file_type']}"
    try:
        get_app_storage().save_file(user["id"], "reports", stored_filename, file_bytes)
    except Exception:
        log_application_exception("Failed to save report in storage backend")
        return jsonify({"error": "Unable to save report right now."}), 500

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        cursor = connection.execute(
            """
            INSERT INTO medical_reports (
                user_id, original_filename, stored_filename, file_type, file_size,
                extraction_status, extracted_text, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user["id"],
                original_name,
                stored_filename,
                extracted["file_type"],
                len(file_bytes),
                extracted["extraction_status"],
                extracted["extracted_text"],
                now_iso,
                now_iso,
            ),
        )
        connection.commit()
        row = connection.execute(
            "SELECT * FROM medical_reports WHERE id = ? AND user_id = ?",
            (cursor.lastrowid, user["id"]),
        ).fetchone()
        return jsonify({"report": _serialize_report_row(row, include_text=True)}), 201
    except Exception:
        connection.rollback()
        try:
            get_app_storage().delete_file(user["id"], "reports", stored_filename)
        except Exception:
            record_orphan_cleanup(
                (os.getenv("STORAGE_BACKEND", "local").strip().lower() or "local"),
                user["id"],
                "reports",
                stored_filename,
                "report upload compensation failed",
            )
            log_application_exception("Failed to roll back report storage")
        log_application_exception("Failed to store uploaded report")
        return jsonify({"error": "Unable to save report right now."}), 500
    finally:
        connection.close()


@app.get("/api/reports/<int:report_id>")
@login_required
def get_report_detail(report_id: int):
    user = current_user()
    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT * FROM medical_reports WHERE id = ? AND user_id = ?",
            (report_id, user["id"]),
        ).fetchone()
        if not row:
            return jsonify({"error": "Report not found."}), 404

        analysis_row = connection.execute(
            "SELECT summary, analysis_json, created_at FROM report_analysis "
            "WHERE report_id = ? AND user_id = ? ORDER BY id DESC LIMIT 1",
            (report_id, user["id"]),
        ).fetchone()
        conv_rows = connection.execute(
            "SELECT id, role, message, created_at FROM report_conversations "
            "WHERE report_id = ? AND user_id = ? ORDER BY id ASC",
            (report_id, user["id"]),
        ).fetchall()

        analysis = None
        if analysis_row:
            try:
                analysis = json.loads(analysis_row["analysis_json"])
            except Exception:
                analysis = {"short_summary": analysis_row["summary"]}

        return jsonify(
            {
                "report": _serialize_report_row(row, include_text=True),
                "analysis": analysis,
                "conversation": [
                    {"id": c["id"], "role": c["role"], "message": c["message"], "created_at": c["created_at"]}
                    for c in conv_rows
                ],
            }
        )
    except Exception:
        log_application_exception("Failed to load report details")
        return jsonify({"error": "Unable to load report details right now."}), 500
    finally:
        connection.close()


@app.delete("/api/reports/<int:report_id>")
@login_required
def delete_report(report_id: int):
    user = current_user()
    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT id, stored_filename FROM medical_reports WHERE id = ? AND user_id = ?",
            (report_id, user["id"]),
        ).fetchone()
        if not row:
            return jsonify({"error": "Report not found."}), 404

        old_data = None
        try:
            old_data = get_app_storage().read_file(
                user["id"], "reports", os.path.basename(row["stored_filename"])
            )
        except FileNotFoundError:
            old_data = None
        get_app_storage().delete_file(user["id"], "reports", os.path.basename(row["stored_filename"]))
        connection.execute("DELETE FROM medical_reports WHERE id = ? AND user_id = ?", (report_id, user["id"]))
        connection.commit()

        return jsonify({"deleted": True, "id": report_id})
    except Exception:
        connection.rollback()
        if "row" in locals() and row and "old_data" in locals() and old_data is not None:
            try:
                get_app_storage().save_file(
                    user["id"],
                    "reports",
                    os.path.basename(row["stored_filename"]),
                    old_data,
                )
            except Exception:
                record_orphan_cleanup(
                    (os.getenv("STORAGE_BACKEND", "local").strip().lower() or "local"),
                    user["id"],
                    "reports",
                    os.path.basename(row["stored_filename"]),
                    "report restoration failed after database deletion failure",
                )
                log_application_exception("Failed to restore report after database deletion failure")
        log_application_exception("Failed to delete report")
        return jsonify({"error": "Unable to delete report right now."}), 500
    finally:
        connection.close()


@app.get("/api/reports/<int:report_id>/download")
@login_required
def download_report(report_id: int):
    user = current_user()
    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT id, original_filename, stored_filename, file_type "
            "FROM medical_reports WHERE id = ? AND user_id = ?",
            (report_id, user["id"]),
        ).fetchone()
        if not row:
            return jsonify({"error": "Report not found."}), 404
        try:
            data = get_app_storage().read_file(
                user["id"], "reports", os.path.basename(row["stored_filename"])
            )
        except FileNotFoundError:
            return jsonify({"error": "Report file not found."}), 404
        except StorageError:
            log_application_exception("Failed to read report from storage backend")
            return jsonify({"error": "Unable to download report right now."}), 500

        download_name = os.path.basename(row["original_filename"]) or f"report.{row['file_type']}"
        return send_file(
            io.BytesIO(data),
            mimetype="application/pdf" if row["file_type"] == "pdf" else "text/plain",
            as_attachment=True,
            download_name=download_name,
        )
    finally:
        connection.close()


@app.post("/api/reports/<int:report_id>/analyze")
@login_required
def analyze_report_route(report_id: int):
    user = current_user()
    data = request.get_json(silent=True) or {}
    language_preference = _safe_text(data.get("language"), 30) or "auto"

    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT id, extracted_text FROM medical_reports WHERE id = ? AND user_id = ?",
            (report_id, user["id"]),
        ).fetchone()
        if not row:
            return jsonify({"error": "Report not found."}), 404

        analysis = get_assistant_service().analyze_medical_report(
            extracted_text=row["extracted_text"],
            language_preference=language_preference,
        )
        safe_summary, quality = ai_quality_service.evaluate_response(
            str(analysis.get("short_summary", "")),
            is_source_grounded=True,
            sources=[{"url": "https://localhost/uploaded-report"}],
            language=str(analysis.get("language", "English")),
        )
        if quality.get("overall_status") == "blocked":
            analysis["short_summary"] = safe_summary
            analysis["important_findings"] = []
        record_ai_quality_event(user["id"], "report_analysis", quality)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        connection.execute(
            "INSERT INTO report_analysis (report_id, user_id, summary, analysis_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (report_id, user["id"], str(analysis.get("short_summary", "")), json.dumps(analysis), now_iso),
        )
        connection.commit()
        return jsonify(
            {
                "analysis": analysis,
                "quality": quality,
                "safety_notice": "AI-generated explanations are for educational purposes only. They are not a diagnosis or a substitute for professional medical advice.",
            }
        )
    except Exception:
        connection.rollback()
        log_application_exception("Failed to analyze report")
        return jsonify({"error": "Unable to analyze report right now."}), 500
    finally:
        connection.close()


@app.post("/api/reports/<int:report_id>/chat")
@login_required
def report_chat_route(report_id: int):
    user = current_user()
    data = request.get_json(silent=True) or {}

    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT id, extracted_text FROM medical_reports WHERE id = ? AND user_id = ?",
            (report_id, user["id"]),
        ).fetchone()
        if not row:
            return jsonify({"error": "Report not found."}), 404

        if data.get("reset"):
            connection.execute(
                "DELETE FROM report_conversations WHERE report_id = ? AND user_id = ?",
                (report_id, user["id"]),
            )
            connection.commit()
            return jsonify({"reset": True, "conversation": []})

        question = _safe_text(data.get("question"), 1000)
        if not question:
            return jsonify({"error": "Question is required."}), 400
        language_preference = _safe_text(data.get("language"), 30) or "auto"

        history_rows = connection.execute(
            "SELECT role, message FROM report_conversations WHERE report_id = ? AND user_id = ? ORDER BY id ASC",
            (report_id, user["id"]),
        ).fetchall()
        history = [{"role": h["role"], "content": h["message"]} for h in history_rows]

        result = get_assistant_service().answer_report_question(
            extracted_text=row["extracted_text"],
            question=question,
            conversation=history,
            language_preference=language_preference,
        )
        safe_answer, quality = ai_quality_service.evaluate_response(
            str(result["answer"]),
            is_source_grounded=True,
            sources=[{"url": "https://localhost/uploaded-report"}],
            language=str(result.get("language", "English")),
        )
        result["answer"] = safe_answer
        record_ai_quality_event(user["id"], "report_chat", quality)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        connection.execute(
            "INSERT INTO report_conversations (report_id, user_id, role, message, created_at) VALUES (?, ?, 'user', ?, ?)",
            (report_id, user["id"], question, now_iso),
        )
        connection.execute(
            "INSERT INTO report_conversations (report_id, user_id, role, message, created_at) VALUES (?, ?, 'assistant', ?, ?)",
            (report_id, user["id"], str(result["answer"]), now_iso),
        )
        connection.commit()

        return jsonify(
            {
                "answer": result["answer"],
                "language": result["language"],
                "is_fallback": bool(result.get("is_fallback", False)),
                "quality": quality,
                "is_emergency": bool(result.get("is_emergency", False)),
                "emergency_category": result.get("emergency_category"),
                "emergency_message": result.get("emergency_message", ""),
                "safety_notice": "AI-generated explanations are for educational purposes only. They are not a diagnosis or a substitute for professional medical advice.",
            }
        )
    except Exception:
        connection.rollback()
        log_application_exception("Failed to answer report question")
        return jsonify({"error": "Unable to answer your question right now."}), 500
    finally:
        connection.close()


@app.get("/passport")
@login_required
def passport_page() -> str:
    return render_template(
        "passport.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
    )


@app.get("/api/passport/available-records")
@login_required
def passport_available_records():
    user = current_user()
    connection = get_db_connection()
    try:
        events = connection.execute(
            "SELECT id, event_type, title, summary, event_date FROM health_events "
            "WHERE user_id = ? ORDER BY event_date DESC, id DESC",
            (user["id"],),
        ).fetchall()
        reports = connection.execute(
            """
            SELECT r.id, r.original_filename, r.file_type, r.created_at,
                   (SELECT ra.summary FROM report_analysis ra
                    WHERE ra.report_id = r.id AND ra.user_id = r.user_id
                    ORDER BY ra.id DESC LIMIT 1) AS ai_summary
            FROM medical_reports r
            WHERE r.user_id = ?
            ORDER BY r.created_at DESC, r.id DESC
            """,
            (user["id"],),
        ).fetchall()
        return jsonify(
            {
                "timeline_events": [dict(e) for e in events],
                "medical_reports": [dict(r) for r in reports],
            }
        )
    except Exception:
        log_application_exception("Failed to load available passport records")
        return jsonify({"error": "Unable to load records right now."}), 500
    finally:
        connection.close()


@app.post("/api/passport/preview")
@login_required
def passport_preview():
    user = current_user()
    data = request.get_json(silent=True) or {}
    event_ids = [int(x) for x in (data.get("event_ids") or []) if str(x).isdigit()]
    report_ids = [int(x) for x in (data.get("report_ids") or []) if str(x).isdigit()]

    connection = get_db_connection()
    try:
        selected_events = []
        if event_ids:
            placeholders = ",".join("?" for _ in event_ids)
            rows = connection.execute(
                f"SELECT id, event_type, title, summary, event_date FROM health_events "
                f"WHERE user_id = ? AND id IN ({placeholders}) ORDER BY event_date DESC",
                [user["id"], *event_ids],
            ).fetchall()
            selected_events = [dict(r) for r in rows]

        selected_reports = []
        if report_ids:
            placeholders = ",".join("?" for _ in report_ids)
            rows = connection.execute(
                f"""
                SELECT r.id, r.original_filename, r.file_type, r.created_at,
                       (SELECT ra.summary FROM report_analysis ra
                        WHERE ra.report_id = r.id AND ra.user_id = r.user_id
                        ORDER BY ra.id DESC LIMIT 1) AS ai_summary
                FROM medical_reports r
                WHERE r.user_id = ? AND r.id IN ({placeholders})
                ORDER BY r.created_at DESC
                """,
                [user["id"], *report_ids],
            ).fetchall()
            selected_reports = [dict(r) for r in rows]

        preview = passport_service.build_passport_preview(
            user_profile=dict(user),
            selected_events=selected_events,
            selected_reports=selected_reports,
            appointment_info={
                "title": _safe_text(data.get("title"), 160),
                "appointment_date": _safe_text(data.get("appointment_date"), 30),
                "doctor_name": _safe_text(data.get("doctor_name"), 120),
                "reason_for_visit": _safe_text(data.get("reason_for_visit"), 500),
            },
            patient_notes=_safe_text(data.get("patient_notes"), 2000),
            questions=data.get("questions") if isinstance(data.get("questions"), list) else None,
        )
        return jsonify({"preview": preview})
    except Exception:
        log_application_exception("Failed to build passport preview")
        return jsonify({"error": "Unable to generate passport preview right now."}), 500
    finally:
        connection.close()


@app.post("/api/passport")
@login_required
def create_passport():
    user = current_user()
    data = request.get_json(silent=True) or {}
    content = data.get("passport_content")
    if not isinstance(content, dict):
        return jsonify({"error": "Valid passport content is required."}), 400

    title = _safe_text(content.get("title") or data.get("title"), 160) or "Doctor Visit Passport"
    appt = content.get("appointment") or {}
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        cursor = connection.execute(
            """
            INSERT INTO doctor_passports (
                user_id, title, appointment_date, doctor_name, reason_for_visit,
                passport_content, pdf_filename, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, '', ?, ?)
            """,
            (
                user["id"],
                title,
                _safe_text(appt.get("appointment_date"), 30),
                _safe_text(appt.get("doctor_name"), 120),
                _safe_text(appt.get("reason_for_visit"), 500),
                json.dumps(content),
                now_iso,
                now_iso,
            ),
        )
        connection.commit()
        return jsonify({"passport_id": cursor.lastrowid, "title": title}), 201
    except Exception:
        connection.rollback()
        log_application_exception("Failed to save passport")
        return jsonify({"error": "Unable to save passport right now."}), 500
    finally:
        connection.close()


@app.get("/api/passport/<int:passport_id>")
@login_required
def get_passport(passport_id: int):
    user = current_user()
    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT * FROM doctor_passports WHERE id = ? AND user_id = ?",
            (passport_id, user["id"]),
        ).fetchone()
        if not row:
            return jsonify({"error": "Passport not found."}), 404
        return jsonify(
            {
                "passport": {
                    "id": row["id"],
                    "title": row["title"],
                    "passport_content": json.loads(row["passport_content"]),
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
            }
        )
    finally:
        connection.close()


@app.put("/api/passport/<int:passport_id>")
@login_required
def update_passport(passport_id: int):
    user = current_user()
    data = request.get_json(silent=True) or {}
    content = data.get("passport_content")
    if not isinstance(content, dict):
        return jsonify({"error": "Valid passport content is required."}), 400
    title = _safe_text(content.get("title"), 160) or "Doctor Visit Passport"
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        cursor = connection.execute(
            "UPDATE doctor_passports SET title = ?, passport_content = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (title, json.dumps(content), now_iso, passport_id, user["id"]),
        )
        connection.commit()
        if cursor.rowcount == 0:
            return jsonify({"error": "Passport not found."}), 404
        return jsonify({"updated": True, "id": passport_id})
    finally:
        connection.close()


@app.post("/api/passport/<int:passport_id>/pdf")
@login_required
def generate_passport_pdf_route(passport_id: int):
    user = current_user()
    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT id, passport_content, pdf_filename FROM doctor_passports WHERE id = ? AND user_id = ?",
            (passport_id, user["id"]),
        ).fetchone()
        if not row:
            return jsonify({"error": "Passport not found."}), 404

        content = json.loads(row["passport_content"])
        pdf_filename = f"passport_{passport_id}_{uuid.uuid4().hex[:8]}.pdf"
        old_pdf_filename = os.path.basename(row["pdf_filename"]) if row["pdf_filename"] else None
        old_pdf_data = None
        if old_pdf_filename:
            try:
                old_pdf_data = get_app_storage().read_file(
                    user["id"], "passports", old_pdf_filename
                )
            except FileNotFoundError:
                old_pdf_data = None
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp_pdf:
            pdf_path = tmp_pdf.name
        try:
            passport_service.render_passport_pdf(content, pdf_path)
            with open(pdf_path, "rb") as handle:
                get_app_storage().save_file(user["id"], "passports", pdf_filename, handle.read())
        finally:
            if os.path.exists(pdf_path):
                os.remove(pdf_path)

        connection.execute(
            "UPDATE doctor_passports SET pdf_filename = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (pdf_filename, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), passport_id, user["id"]),
        )
        connection.commit()
        superseded_cleanup_status = "none"
        if old_pdf_filename and old_pdf_filename != pdf_filename:
            try:
                get_app_storage().delete_file(user["id"], "passports", old_pdf_filename)
            except Exception:
                superseded_cleanup_status = "pending_retry"
                record_orphan_cleanup(
                    (os.getenv("STORAGE_BACKEND", "local").strip().lower() or "local"),
                    user["id"],
                    "passports",
                    old_pdf_filename,
                    "superseded passport cleanup failed",
                )
                log_application_exception("Failed to remove previously generated passport PDF")
        return jsonify({
            "pdf_ready": True,
            "download_url": url_for("download_passport_pdf", passport_id=passport_id),
            "superseded_cleanup_status": superseded_cleanup_status,
        })
    except Exception:
        connection.rollback()
        if "pdf_filename" in locals():
            try:
                get_app_storage().delete_file(user["id"], "passports", pdf_filename)
            except Exception:
                record_orphan_cleanup(
                    (os.getenv("STORAGE_BACKEND", "local").strip().lower() or "local"),
                    user["id"],
                    "passports",
                    pdf_filename,
                    "passport generation compensation failed",
                )
                log_application_exception("Failed to roll back generated passport PDF")
        log_application_exception("Failed to generate passport PDF")
        return jsonify({"error": "Unable to generate passport PDF right now."}), 500
    finally:
        connection.close()


@app.get("/api/passport/<int:passport_id>/download")
@login_required
def download_passport_pdf(passport_id: int):
    user = current_user()
    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT id, pdf_filename FROM doctor_passports WHERE id = ? AND user_id = ?",
            (passport_id, user["id"]),
        ).fetchone()
        if not row or not row["pdf_filename"]:
            return jsonify({"error": "Passport PDF not found."}), 404

        try:
            pdf_data = get_app_storage().read_file(
                user["id"], "passports", os.path.basename(row["pdf_filename"])
            )
        except FileNotFoundError:
            return jsonify({"error": "Passport PDF not found."}), 404
        except StorageError:
            log_application_exception("Failed to read passport PDF from storage backend")
            return jsonify({"error": "Unable to download passport PDF right now."}), 500
        return send_file(
            io.BytesIO(pdf_data),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"medi_passport_{passport_id}.pdf",
        )
    finally:
        connection.close()


@app.delete("/api/passport/<int:passport_id>")
@login_required
def delete_passport(passport_id: int):
    user = current_user()
    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT id, pdf_filename FROM doctor_passports WHERE id = ? AND user_id = ?",
            (passport_id, user["id"]),
        ).fetchone()
        if not row:
            return jsonify({"error": "Passport not found."}), 404
        old_pdf_data = None
        if row["pdf_filename"]:
            try:
                old_pdf_data = get_app_storage().read_file(
                    user["id"], "passports", os.path.basename(row["pdf_filename"])
                )
            except FileNotFoundError:
                old_pdf_data = None
        if row["pdf_filename"]:
            get_app_storage().delete_file(
                user["id"], "passports", os.path.basename(row["pdf_filename"])
            )
        connection.execute(
            "DELETE FROM doctor_passports WHERE id = ? AND user_id = ?",
            (passport_id, user["id"]),
        )
        connection.commit()
        return jsonify({"deleted": True, "id": passport_id})
    except Exception:
        connection.rollback()
        if "row" in locals() and row and row["pdf_filename"] and "old_pdf_data" in locals() and old_pdf_data is not None:
            try:
                get_app_storage().save_file(
                    user["id"],
                    "passports",
                    os.path.basename(row["pdf_filename"]),
                    old_pdf_data,
                )
            except Exception:
                record_orphan_cleanup(
                    (os.getenv("STORAGE_BACKEND", "local").strip().lower() or "local"),
                    user["id"],
                    "passports",
                    os.path.basename(row["pdf_filename"]),
                    "passport restoration failed after database deletion failure",
                )
                log_application_exception("Failed to restore passport PDF after database deletion failure")
        log_application_exception("Failed to delete passport")
        return jsonify({"error": "Unable to delete passport right now."}), 500
    finally:
        connection.close()


@app.get("/vault")
@login_required
def vault_page() -> str:
    return render_template(
        "vault.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
    )


@app.get("/api/vault/overview")
@login_required
def vault_overview():
    user = current_user()
    current_sid_hash = _hash_token(session.get("sid", "")) if session.get("sid") else ""
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        timeline_count = connection.execute("SELECT COUNT(*) FROM health_events WHERE user_id = ?", (user["id"],)).fetchone()[0]
        reports_count = connection.execute("SELECT COUNT(*) FROM medical_reports WHERE user_id = ?", (user["id"],)).fetchone()[0]
        passports_count = connection.execute("SELECT COUNT(*) FROM doctor_passports WHERE user_id = ?", (user["id"],)).fetchone()[0]

        share_rows = connection.execute(
            "SELECT id, title, expires_at, revoked_at, created_at FROM share_grants WHERE user_id = ? ORDER BY id DESC",
            (user["id"],),
        ).fetchall()
        shares = []
        active_shares_count = 0
        for s in share_rows:
            if s["revoked_at"]:
                status = "revoked"
            elif s["expires_at"] <= now_iso:
                status = "expired"
            else:
                status = "active"
                active_shares_count += 1
            items = connection.execute(
                "SELECT record_type, record_id FROM share_items WHERE share_id = ?",
                (s["id"],),
            ).fetchall()
            shares.append(
                {
                    "id": s["id"],
                    "title": s["title"],
                    "status": status,
                    "expires_at": s["expires_at"],
                    "created_at": s["created_at"],
                    "item_count": len(items),
                }
            )

        sess_rows = connection.execute(
            "SELECT id, session_token_hash, user_agent, created_at, last_active_at, revoked_at "
            "FROM user_sessions WHERE user_id = ? AND revoked_at IS NULL ORDER BY id DESC",
            (user["id"],),
        ).fetchall()
        sessions = [
            {
                "id": sr["id"],
                "user_agent": sr["user_agent"],
                "created_at": sr["created_at"],
                "last_active_at": sr["last_active_at"],
                "is_current": bool(current_sid_hash and hmac.compare_digest(sr["session_token_hash"], current_sid_hash)),
            }
            for sr in sess_rows
        ]

        logs = connection.execute(
            "SELECT event_type, status, details, created_at FROM security_audit_logs "
            "WHERE user_id = ? ORDER BY id DESC LIMIT 20",
            (user["id"],),
        ).fetchall()

        return jsonify(
            {
                "counts": {
                    "timeline": timeline_count,
                    "reports": reports_count,
                    "passports": passports_count,
                    "active_shares": active_shares_count,
                },
                "shares": shares,
                "sessions": sessions,
                "audit_logs": [dict(l) for l in logs],
            }
        )
    finally:
        connection.close()


SHARE_EXPIRY_HOURS = {"1h": 1, "24h": 24, "7d": 168, "30d": 720}


@app.post("/api/vault/shares")
@login_required
def create_vault_share():
    user = current_user()
    data = request.get_json(silent=True) or {}
    expiry_key = _safe_text(data.get("expiry"), 10) or "24h"
    if expiry_key not in SHARE_EXPIRY_HOURS:
        return jsonify({"error": "Invalid expiry option."}), 400

    title = _safe_text(data.get("title"), 120) or "Shared Health Summary"
    event_ids = [int(x) for x in (data.get("event_ids") or []) if str(x).isdigit()]
    report_ids = [int(x) for x in (data.get("report_ids") or []) if str(x).isdigit()]
    passport_ids = [int(x) for x in (data.get("passport_ids") or []) if str(x).isdigit()]
    if not (event_ids or report_ids or passport_ids):
        return jsonify({"error": "Select at least one record to share."}), 400

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    expires_iso = (now_dt + timedelta(hours=SHARE_EXPIRY_HOURS[expiry_key])).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)

    connection = get_db_connection()
    try:
        verified_items: list[tuple[str, int]] = []
        for eid in event_ids:
            if connection.execute("SELECT 1 FROM health_events WHERE id = ? AND user_id = ?", (eid, user["id"])).fetchone():
                verified_items.append(("timeline", eid))
        for rid in report_ids:
            if connection.execute("SELECT 1 FROM medical_reports WHERE id = ? AND user_id = ?", (rid, user["id"])).fetchone():
                verified_items.append(("report", rid))
        for pid in passport_ids:
            if connection.execute("SELECT 1 FROM doctor_passports WHERE id = ? AND user_id = ?", (pid, user["id"])).fetchone():
                verified_items.append(("passport", pid))

        if not verified_items:
            return jsonify({"error": "No valid owned records selected."}), 400

        cursor = connection.execute(
            "INSERT INTO share_grants (user_id, token_hash, title, expires_at, created_at) VALUES (?, ?, ?, ?, ?)",
            (user["id"], token_hash, title, expires_iso, now_iso),
        )
        share_id = cursor.lastrowid
        for rtype, rid in verified_items:
            connection.execute(
                "INSERT INTO share_items (share_id, record_type, record_id) VALUES (?, ?, ?)",
                (share_id, rtype, rid),
            )
        connection.commit()
        log_security_event(user["id"], "share_created", "success", f"Share {share_id} created ({len(verified_items)} items)")
        return jsonify({"share_id": share_id, "share_url": url_for("view_shared_records", token=raw_token), "expires_at": expires_iso}), 201
    except Exception:
        connection.rollback()
        log_application_exception("Failed to create share")
        return jsonify({"error": "Unable to create share right now."}), 500
    finally:
        connection.close()


@app.post("/api/vault/shares/<int:share_id>/revoke")
@login_required
def revoke_vault_share(share_id: int):
    user = current_user()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        cursor = connection.execute(
            "UPDATE share_grants SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
            (now_iso, share_id, user["id"]),
        )
        connection.commit()
        if cursor.rowcount == 0:
            return jsonify({"error": "Share not found."}), 404
        log_security_event(user["id"], "share_revoked", "success", f"Share {share_id} revoked")
        return jsonify({"revoked": True, "id": share_id})
    finally:
        connection.close()


@app.get("/share/<token>")
def view_shared_records(token: str):
    token_hash = _hash_token(token)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        grant = connection.execute(
            "SELECT id, user_id, title, expires_at, revoked_at, created_at FROM share_grants WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()
        if not grant or grant["revoked_at"] is not None or grant["expires_at"] <= now_iso:
            return jsonify({"error": "This share link is invalid, expired, or revoked."}), 404

        items = connection.execute(
            "SELECT record_type, record_id FROM share_items WHERE share_id = ?",
            (grant["id"],),
        ).fetchall()

        timeline_records = []
        report_records = []
        passport_records = []
        for it in items:
            if it["record_type"] == "timeline":
                row = connection.execute(
                    "SELECT event_type, title, summary, event_date FROM health_events WHERE id = ? AND user_id = ?",
                    (it["record_id"], grant["user_id"]),
                ).fetchone()
                if row:
                    timeline_records.append(dict(row))
            elif it["record_type"] == "report":
                row = connection.execute(
                    "SELECT original_filename, file_type, extracted_text, created_at FROM medical_reports WHERE id = ? AND user_id = ?",
                    (it["record_id"], grant["user_id"]),
                ).fetchone()
                if row:
                    report_records.append(dict(row))
            elif it["record_type"] == "passport":
                row = connection.execute(
                    "SELECT title, passport_content, created_at FROM doctor_passports WHERE id = ? AND user_id = ?",
                    (it["record_id"], grant["user_id"]),
                ).fetchone()
                if row:
                    passport_records.append({"title": row["title"], "content": json.loads(row["passport_content"]), "created_at": row["created_at"]})

        log_security_event(grant["user_id"], "share_accessed", "success", f"Share {grant['id']} viewed (read-only)")
        return jsonify(
            {
                "read_only": True,
                "title": grant["title"],
                "expires_at": grant["expires_at"],
                "timeline_events": timeline_records,
                "medical_reports": report_records,
                "doctor_passports": passport_records,
            }
        )
    finally:
        connection.close()


@app.post("/api/vault/sessions/<int:session_id>/revoke")
@login_required
def revoke_session(session_id: int):
    user = current_user()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        cursor = connection.execute(
            "UPDATE user_sessions SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
            (now_iso, session_id, user["id"]),
        )
        connection.commit()
        if cursor.rowcount == 0:
            return jsonify({"error": "Session not found."}), 404
        log_security_event(user["id"], "session_revoked", "success", f"Session {session_id} revoked")
        return jsonify({"revoked": True, "id": session_id})
    finally:
        connection.close()


@app.post("/api/vault/sessions/revoke-others")
@login_required
def revoke_other_sessions():
    user = current_user()
    raw_sid = session.get("sid")
    if not raw_sid:
        return jsonify({"revoked_count": 0})
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        cursor = connection.execute(
            "UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND session_token_hash != ? AND revoked_at IS NULL",
            (now_iso, user["id"], _hash_token(raw_sid)),
        )
        connection.commit()
        log_security_event(user["id"], "sessions_revoked_others", "success", f"Revoked {cursor.rowcount} other session(s)")
        return jsonify({"revoked_count": cursor.rowcount})
    finally:
        connection.close()


@app.post("/api/vault/export")
@login_required
def export_user_data():
    user = current_user()
    connection = get_db_connection()
    tmp_zip = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    tmp_zip_path = tmp_zip.name
    tmp_zip.close()
    try:
        events = [dict(r) for r in connection.execute("SELECT id, event_type, title, summary, event_date, created_at FROM health_events WHERE user_id = ?", (user["id"],)).fetchall()]
        reports = [dict(r) for r in connection.execute("SELECT id, original_filename, file_type, file_size, extraction_status, extracted_text, created_at FROM medical_reports WHERE user_id = ?", (user["id"],)).fetchall()]
        passports = [dict(r) for r in connection.execute("SELECT id, title, appointment_date, doctor_name, reason_for_visit, passport_content, created_at FROM doctor_passports WHERE user_id = ?", (user["id"],)).fetchall()]

        with zipfile.ZipFile(tmp_zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("profile.json", json.dumps({"id": user["id"], "full_name": user["full_name"], "email": user["email"], "location": user["location"]}, indent=2))
            zf.writestr("timeline.json", json.dumps(events, indent=2))
            zf.writestr("reports.json", json.dumps(reports, indent=2))
            zf.writestr("passports.json", json.dumps(passports, indent=2))

        log_security_event(user["id"], "data_exported", "success", "Personal data archive exported")
        with open(tmp_zip_path, "rb") as f:
            data_bytes = f.read()
        return app.response_class(
            data_bytes,
            mimetype="application/zip",
            headers={"Content-Disposition": f"attachment; filename=medi_export_user_{user['id']}.zip"},
        )
    finally:
        connection.close()
        if os.path.exists(tmp_zip_path):
            os.remove(tmp_zip_path)


@app.post("/api/vault/retry-orphan-cleanup")
@login_required
def retry_orphan_cleanup():
    user = current_user()
    connection = get_db_connection()
    protected = set()
    try:
        report_rows = connection.execute(
            "SELECT stored_filename FROM medical_reports WHERE user_id = ?",
            (user["id"],),
        ).fetchall()
        passport_rows = connection.execute(
            "SELECT pdf_filename FROM doctor_passports WHERE user_id = ? AND pdf_filename != ''",
            (user["id"],),
        ).fetchall()
        for row in report_rows:
            protected.add((user["id"], "reports", os.path.basename(row["stored_filename"])))
        for row in passport_rows:
            protected.add((user["id"], "passports", os.path.basename(row["pdf_filename"])))
    finally:
        connection.close()
    try:
        result = OrphanCleanupManifest(ORPHAN_MANIFEST_PATH).retry(
            get_app_storage(),
            protected_keys=protected,
            user_id=user["id"],
        )
        return jsonify({"cleanup": result})
    except Exception:
        log_application_exception("Failed to retry orphan cleanup")
        return jsonify({"error": "Unable to retry orphan cleanup right now."}), 500


@app.post("/api/vault/delete-account")
@login_required
def delete_account():
    user = current_user()
    data = request.get_json(silent=True) or {}
    if data.get("confirm") != "DELETE":
        return jsonify({"error": "Type DELETE to confirm account deletion."}), 400

    uid = user["id"]
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        storage = get_app_storage()
        storage.delete_user_files(uid, "reports")
        storage.delete_user_files(uid, "passports")
        connection.execute("UPDATE share_grants SET revoked_at = ? WHERE user_id = ?", (now_iso, uid))
        connection.execute("UPDATE user_sessions SET revoked_at = ? WHERE user_id = ?", (now_iso, uid))
        connection.execute("DELETE FROM users WHERE id = ?", (uid,))
        connection.commit()
    except Exception:
        connection.rollback()
        log_application_exception("Failed to delete account")
        return jsonify({"error": "Unable to delete account right now."}), 500
    finally:
        connection.close()

    session.clear()
    return jsonify({"deleted": True})


def record_ai_quality_event(user_id: int, response_type: str, quality: dict[str, Any]) -> None:
    connection = get_db_connection()
    try:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        connection.execute(
            """
            INSERT INTO ai_quality_events (
                user_id, response_type, overall_status, grounding_status,
                completeness_status, safety_status, uncertainty_status,
                issue_categories, actions_taken, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                response_type[:40],
                str(quality.get("overall_status", "evaluation_unavailable"))[:40],
                str(quality.get("grounding_status", "unknown"))[:40],
                str(quality.get("completeness_status", "unknown"))[:40],
                str(quality.get("safety_status", "unknown"))[:40],
                str(quality.get("uncertainty_status", "unknown"))[:40],
                json.dumps(quality.get("issues", [])),
                json.dumps(quality.get("actions_taken", [])),
                now_iso,
            ),
        )
        connection.commit()
    except Exception:
        log_application_exception("Failed to record AI quality event")
    finally:
        connection.close()


@app.get("/quality-monitor")
@login_required
def quality_monitor_page() -> str:
    return render_template(
        "quality_monitor.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
    )


@app.get("/api/quality/overview")
@login_required
def quality_overview():
    user = current_user()
    connection = get_db_connection()
    try:
        rows = connection.execute(
            "SELECT overall_status, issue_categories FROM ai_quality_events WHERE user_id = ?",
            (user["id"],),
        ).fetchall()
        counts = {
            "total": len(rows),
            "passed": 0,
            "passed_with_warnings": 0,
            "needs_revision": 0,
            "blocked": 0,
            "evaluation_unavailable": 0,
        }
        issue_counts: dict[str, int] = {}
        for r in rows:
            st = r["overall_status"]
            if st in counts:
                counts[st] += 1
            try:
                for iss in json.loads(r["issue_categories"] or "[]"):
                    issue_counts[iss] = issue_counts.get(iss, 0) + 1
            except Exception:
                pass
        return jsonify({"counts": counts, "issue_categories": issue_counts})
    finally:
        connection.close()


@app.get("/api/quality/events")
@login_required
def quality_events():
    user = current_user()
    connection = get_db_connection()
    try:
        rows = connection.execute(
            "SELECT id, response_type, overall_status, grounding_status, safety_status, issue_categories, actions_taken, created_at "
            "FROM ai_quality_events WHERE user_id = ? ORDER BY id DESC LIMIT 30",
            (user["id"],),
        ).fetchall()
        events = []
        for r in rows:
            d = dict(r)
            d["issue_categories"] = json.loads(d["issue_categories"] or "[]")
            d["actions_taken"] = json.loads(d["actions_taken"] or "[]")
            events.append(d)
        return jsonify({"events": events})
    finally:
        connection.close()


@app.get("/interoperability")
@login_required
def interoperability_page() -> str:
    return render_template(
        "interoperability.html",
        app_title=os.getenv("APP_TITLE", "Sehat Meta"),
        current_user=current_user(),
    )


@app.post("/api/fhir/export")
@login_required
def fhir_export():
    user = current_user()
    connection = get_db_connection()
    try:
        events = [dict(r) for r in connection.execute("SELECT id, event_type, title, summary, event_date FROM health_events WHERE user_id = ? ORDER BY event_date DESC", (user["id"],)).fetchall()]
        reports = [dict(r) for r in connection.execute("SELECT id, original_filename, file_type, created_at FROM medical_reports WHERE user_id = ? ORDER BY created_at DESC", (user["id"],)).fetchall()]
        result = fhir_service.build_fhir_bundle(dict(user), events, reports)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        connection.execute(
            "INSERT INTO fhir_exports (user_id, included_count, excluded_count, status, created_at) VALUES (?, ?, ?, 'completed', ?)",
            (user["id"], result["summary"]["included_count"], result["summary"]["excluded_count"], now_iso),
        )
        connection.commit()
        log_security_event(user["id"], "fhir_export", "success", f"Exported {result['summary']['included_count']} FHIR resource(s)")
        return jsonify(result)
    finally:
        connection.close()


@app.post("/api/fhir/import/preview")
@login_required
def fhir_import_preview():
    user = current_user()
    uploaded_bundle = request.files.get("bundle")
    if uploaded_bundle:
        try:
            raw_bytes = uploaded_bundle.stream.read(MAX_FHIR_IMPORT_BYTES + 1)
        finally:
            uploaded_bundle.close()
    else:
        raw_bytes = request.stream.read(MAX_FHIR_IMPORT_BYTES + 1)

    connection = get_db_connection()
    try:
        events = [dict(r) for r in connection.execute("SELECT title, event_date FROM health_events WHERE user_id = ?", (user["id"],)).fetchall()]
        ext_rows = connection.execute("SELECT resource_type, external_id FROM fhir_import_records WHERE user_id = ?", (user["id"],)).fetchall()
        existing_ext = {(r["resource_type"], r["external_id"]) for r in ext_rows}
        preview = fhir_service.validate_and_preview_bundle(raw_bytes, events, existing_ext)

        preview_id = secrets.token_urlsafe(24)
        now_dt = datetime.now(timezone.utc)
        expires_iso = (now_dt + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
        connection.execute(
            "INSERT INTO fhir_pending_imports (preview_id, user_id, preview_json, expires_at, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
            (preview_id, user["id"], json.dumps(preview), expires_iso, now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")),
        )
        connection.commit()
        return jsonify({"preview_id": preview_id, "expires_at": expires_iso, "preview": preview})
    except FhirValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        connection.rollback()
        log_application_exception("FHIR import preview failed")
        return jsonify({"error": "Unable to preview FHIR Bundle right now."}), 500
    finally:
        connection.close()


@app.delete("/api/fhir/import/preview/<preview_id>")
@login_required
def cancel_fhir_preview(preview_id: str):
    user = current_user()
    connection = get_db_connection()
    try:
        cursor = connection.execute(
            "DELETE FROM fhir_pending_imports WHERE preview_id = ? AND user_id = ?",
            (preview_id, user["id"]),
        )
        connection.commit()
        if cursor.rowcount == 0:
            return jsonify({"error": "Preview not found."}), 404
        return jsonify({"cancelled": True})
    finally:
        connection.close()


@app.post("/api/fhir/import/confirm")
@login_required
def fhir_import_confirm():
    user = current_user()
    data = request.get_json(silent=True) or {}
    preview_id = _safe_text(data.get("preview_id"), 80)
    if not preview_id or data.get("confirm") is not True:
        return jsonify({"error": "Valid preview_id and explicit confirmation are required."}), 400

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT preview_json, expires_at, status FROM fhir_pending_imports WHERE preview_id = ? AND user_id = ?",
            (preview_id, user["id"]),
        ).fetchone()
        if not row or row["status"] != "pending" or row["expires_at"] <= now_iso:
            return jsonify({"error": "Import preview is invalid or expired."}), 404

        preview = json.loads(row["preview_json"])
        importable = preview.get("importable") or []
        rejected_count = len(preview.get("unsupported") or []) + len(preview.get("invalid") or []) + len(preview.get("duplicates") or [])

        imp_cursor = connection.execute(
            "INSERT INTO fhir_imports (user_id, status, imported_count, rejected_count, created_at) VALUES (?, 'completed', ?, ?, ?)",
            (user["id"], len(importable), rejected_count, now_iso),
        )
        import_id = imp_cursor.lastrowid

        for item in importable:
            ev_cursor = connection.execute(
                "INSERT INTO health_events (user_id, event_type, title, summary, event_date, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user["id"], item["event_type"], item["title"], item["summary"], item["event_date"], now_iso, now_iso),
            )
            connection.execute(
                "INSERT INTO fhir_import_records (import_id, user_id, resource_type, external_id, local_record_id, provenance) VALUES (?, ?, ?, ?, ?, ?)",
                (import_id, user["id"], item["resourceType"], item["external_id"], ev_cursor.lastrowid, item["provenance"]),
            )

        connection.execute("UPDATE fhir_pending_imports SET status = 'confirmed' WHERE preview_id = ? AND user_id = ?", (preview_id, user["id"]))
        connection.commit()
        log_security_event(user["id"], "fhir_import", "success", f"Imported {len(importable)} FHIR record(s)")
        return jsonify({"imported": True, "import_id": import_id, "imported_count": len(importable), "rejected_count": rejected_count})
    except Exception:
        connection.rollback()
        log_application_exception("FHIR import confirmation failed")
        return jsonify({"error": "Unable to complete FHIR import right now."}), 500
    finally:
        connection.close()


@app.get("/api/fhir/exports")
@login_required
def list_fhir_exports():
    user = current_user()
    connection = get_db_connection()
    try:
        rows = connection.execute("SELECT id, included_count, excluded_count, status, created_at FROM fhir_exports WHERE user_id = ? ORDER BY id DESC LIMIT 20", (user["id"],)).fetchall()
        return jsonify({"exports": [dict(r) for r in rows]})
    finally:
        connection.close()


@app.get("/api/fhir/imports")
@login_required
def list_fhir_imports():
    user = current_user()
    connection = get_db_connection()
    try:
        rows = connection.execute("SELECT id, status, imported_count, rejected_count, created_at FROM fhir_imports WHERE user_id = ? ORDER BY id DESC LIMIT 20", (user["id"],)).fetchall()
        return jsonify({"imports": [dict(r) for r in rows]})
    finally:
        connection.close()


@app.get("/api/health")
def health():
    return jsonify({"status": "ok", "service": "medi-ai"})


@app.get("/api/liveness")
def liveness():
    return jsonify({"status": "alive", "service": "medi-ai"})


@app.get("/api/readiness")
def readiness():
    checks: dict[str, str] = {}
    try:
        connection = get_db_connection()
        try:
            connection.execute("SELECT 1").fetchone()
            checks["database"] = "ready"
        finally:
            connection.close()
    except Exception:
        checks["database"] = "unavailable"

    try:
        storage = get_app_storage()
        if hasattr(storage, "bucket_name"):
            if not storage._bucket.exists():
                raise RuntimeError("storage bucket unavailable")
        checks["storage"] = "ready"
    except Exception:
        checks["storage"] = "unavailable"

    ready = all(status == "ready" for status in checks.values())
    return jsonify({"status": "ready" if ready else "not_ready", "checks": checks}), 200 if ready else 503


@app.post("/api/transcribe")
@login_required
def transcribe_audio():
    audio = request.files.get("audio")
    if not audio or not audio.filename:
        return jsonify({"error": "Audio file is required."}), 400
    language_preference = str(request.form.get("language", "auto")).strip() or "auto"

    try:
        transcript, detected_language = get_assistant_service().transcribe_audio(audio, language_preference)
        return jsonify({"transcript": transcript, "detected_language": detected_language})
    except Exception:
        log_application_exception("Audio transcription failed")
        return jsonify({"error": "Unable to transcribe audio right now."}), 500


@app.post("/api/chat")
@login_required
def chat():
    data = request.get_json(silent=True) or {}
    user_message = str(data.get("message", "")).strip()
    if not user_message:
        return jsonify({"error": "Message is required."}), 400

    language_preference = str(data.get("language", "auto")).strip() or "auto"
    speak_response = bool(data.get("speak_response", True))
    conversation = _safe_messages(data.get("messages"))
    patient_context = {
        "age_group": _safe_text(data.get("age_group"), 80),
        "conditions": _safe_text(data.get("conditions"), 500),
        "medications": _safe_text(data.get("medications"), 500),
        "focus": _safe_text(data.get("focus"), 120),
    }

    try:
        service = get_assistant_service()
        if hasattr(service, "detect_emergency"):
            emergency_info = service.detect_emergency(user_message, language_preference)
        else:
            emergency_info = {
                "is_emergency": False,
                "emergency_category": None,
                "emergency_message": "",
                "emergency_language": language_preference if language_preference != "auto" else "English",
            }
        knowledge_context = knowledge_service.retrieve_verified_knowledge(user_message)
        try:
            response_payload = service.generate_medical_response(
                user_message=user_message,
                conversation=conversation,
                language_preference=language_preference,
                patient_context=patient_context,
                knowledge_context=knowledge_context,
            )
        except TypeError:
            response_payload = service.generate_medical_response(
                user_message=user_message,
                conversation=conversation,
                language_preference=language_preference,
                patient_context=patient_context,
            )

        user = current_user()
        safe_reply, quality = ai_quality_service.evaluate_response(
            str(response_payload["reply"]),
            is_source_grounded=bool(response_payload.get("is_source_grounded", False)),
            sources=response_payload.get("sources", []),
            language=str(response_payload.get("language", "English")),
        )
        if quality.get("overall_status") == "blocked":
            response_payload["reply"] = safe_reply
            response_payload["sections"] = [
                {"key": "answer", "title": "Safety Notice", "icon": "Warning", "content": safe_reply}
            ]
            response_payload["speech_text"] = safe_reply
        if user:
            record_ai_quality_event(user["id"], "chat", quality)

        audio_base64 = None
        audio_warning = None
        if speak_response:
            try:
                audio_bytes = service.synthesize_speech(
                    response_payload["speech_text"],
                    response_payload["language"],
                )
                audio_base64 = base64.b64encode(audio_bytes).decode("utf-8")
            except Exception as exc:
                audio_warning = (
                    "Voice playback is unavailable right now."
                    if app.config["APP_ENV"] == "production"
                    else str(exc)
                )

        return jsonify(
            {
                "reply": response_payload["reply"],
                "sections": response_payload["sections"],
                "language": response_payload["language"],
                "speech_text": response_payload["speech_text"],
                "audio_base64": audio_base64,
                "audio_mime_type": "audio/mpeg" if audio_base64 else None,
                "audio_warning": audio_warning,
                "is_fallback": bool(response_payload.get("is_fallback", False)),
                "quality": quality,
                "is_source_grounded": bool(response_payload.get("is_source_grounded", False)),
                "sources": response_payload.get("sources", []),
                "is_emergency": bool(emergency_info.get("is_emergency", False)),
                "emergency_category": emergency_info.get("emergency_category"),
                "emergency_message": emergency_info.get("emergency_message", ""),
                "emergency_language": emergency_info.get("emergency_language", response_payload["language"]),
                "safety_notice": (
                    "This assistant gives general educational guidance only. "
                    "For emergencies, severe symptoms, pregnancy concerns, or prescription decisions, "
                    "please contact a licensed doctor or emergency service immediately."
                ),
            }
        )
    except Exception:
        log_application_exception("Chat response generation failed")
        return jsonify({"error": "The AI provider did not respond. Please try again."}), 502


@app.post("/api/tts")
@login_required
def text_to_speech():
    data = request.get_json(silent=True) or {}
    text = _safe_text(data.get("text"), 4000)
    if not text:
        return jsonify({"error": "Text is required."}), 400
    language_preference = str(data.get("language", "auto")).strip() or "auto"

    try:
        audio_bytes = get_assistant_service().synthesize_speech(text, language_preference)
        audio_base64 = base64.b64encode(audio_bytes).decode("utf-8")
        return jsonify({"audio_base64": audio_base64, "audio_mime_type": "audio/mpeg"})
    except Exception:
        log_application_exception("Text-to-speech generation failed")
        return jsonify({"error": "Unable to generate speech right now."}), 500


@app.post("/api/chat-summary")
@login_required
def chat_summary():
    data = request.get_json(silent=True) or {}
    conversation = _safe_messages(data.get("messages"))
    if not conversation:
        return jsonify({"error": "Conversation history is required."}), 400

    patient_context = {
        "age_group": _safe_text(data.get("age_group"), 80),
        "conditions": _safe_text(data.get("conditions"), 500),
        "medications": _safe_text(data.get("medications"), 500),
        "focus": _safe_text(data.get("focus"), 120),
    }
    language_preference = str(data.get("language", "auto")).strip() or "auto"

    try:
        summary = get_assistant_service().generate_visit_summary(
            conversation=conversation,
            patient_context=patient_context,
            language_preference=language_preference,
        )
        return jsonify({"summary": summary})
    except Exception:
        log_application_exception("Visit summary generation failed")
        return jsonify({"error": "Unable to generate visit summary right now."}), 500


if __name__ == "__main__":
    if APP_ENV == "production":
        raise SystemExit("The Flask development server is disabled in production; use a production WSGI server.")
    init_db()
    debug_mode = APP_ENV == "development" and os.getenv("FLASK_DEBUG", "false").strip().lower() in {"1", "true", "yes", "on"}
    host = os.getenv("FLASK_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.getenv("PORT", "5000"))
    print(f"Medi AI Care Companion is available at http://localhost:{port}")
    app.run(debug=debug_mode, host=host, port=port)
