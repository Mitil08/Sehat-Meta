import os
import re
import sqlite3
from typing import Any, Optional


def is_postgres_url(database_url: Optional[str] = None) -> bool:
    url = (database_url if database_url is not None else os.getenv("DATABASE_URL", "")).strip().lower()
    return url.startswith("postgres://") or url.startswith("postgresql://")


class CompatCursor:
    """Wraps sqlite3.Cursor or psycopg2 RealDictCursor with unified ? -> %s and lastrowid."""

    def __init__(self, raw_cursor: Any, is_postgres: bool) -> None:
        self._cur = raw_cursor
        self._is_pg = is_postgres
        self.lastrowid: Optional[int] = getattr(raw_cursor, "lastrowid", None)

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> list[Any]:
        return self._cur.fetchall()


class CompatConnection:
    """Unified connection wrapper supporting SQLite (dev/tests) and PostgreSQL (production)."""

    def __init__(self, raw_conn: Any, is_postgres: bool) -> None:
        self._conn = raw_conn
        self._is_pg = is_postgres

    def execute(self, sql: str, params: Any = ()) -> CompatCursor:
        if not self._is_pg:
            cur = self._conn.execute(sql, params)
            return CompatCursor(cur, False)

        pg_sql = sql.replace("?", "%s")
        is_insert = bool(re.match(r"^\s*INSERT\s+INTO\s+", pg_sql, flags=re.IGNORECASE))
        has_returning = bool(re.search(r"\bRETURNING\b", pg_sql, flags=re.IGNORECASE))
        # Append RETURNING id for auto-increment tables (skip fhir_pending_imports which has TEXT PK preview_id)
        if is_insert and not has_returning and "fhir_pending_imports" not in pg_sql:
            pg_sql = pg_sql.rstrip().rstrip(";") + " RETURNING id"

        cur = self._conn.cursor()
        cur.execute(pg_sql, params)
        compat = CompatCursor(cur, True)
        if is_insert and not has_returning and "fhir_pending_imports" not in pg_sql:
            row = cur.fetchone()
            if row is not None:
                compat.lastrowid = row["id"] if isinstance(row, dict) else row[0]
        return compat

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


def open_db_connection(sqlite_path: str, database_url: Optional[str] = None) -> CompatConnection:
    url = (database_url if database_url is not None else os.getenv("DATABASE_URL", "")).strip()
    if is_postgres_url(url):
        import psycopg2
        from psycopg2.extras import RealDictCursor

        try:
            connect_timeout = max(1, int(os.getenv("DATABASE_CONNECT_TIMEOUT_SECONDS", "10")))
        except (TypeError, ValueError):
            connect_timeout = 10
        conn = psycopg2.connect(
            url,
            cursor_factory=RealDictCursor,
            connect_timeout=connect_timeout,
            application_name=os.getenv("DATABASE_APPLICATION_NAME", "sehat-meta"),
        )
        return CompatConnection(conn, True)

    conn = sqlite3.connect(sqlite_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return CompatConnection(conn, False)


def get_schema_statements(is_postgres: bool) -> list[str]:
    pk = "SERIAL PRIMARY KEY" if is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
    return [
        f"""
        CREATE TABLE IF NOT EXISTS users (
            id {pk},
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            location TEXT DEFAULT ''
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS health_events (
            id {pk},
            user_id INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            event_date TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_health_events_user_date ON health_events (user_id, event_date DESC, id DESC)",
        f"""
        CREATE TABLE IF NOT EXISTS medical_reports (
            id {pk},
            user_id INTEGER NOT NULL,
            original_filename TEXT NOT NULL,
            stored_filename TEXT NOT NULL,
            file_type TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            extraction_status TEXT NOT NULL,
            extracted_text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_medical_reports_user_created ON medical_reports (user_id, created_at DESC, id DESC)",
        f"""
        CREATE TABLE IF NOT EXISTS report_analysis (
            id {pk},
            report_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            summary TEXT NOT NULL,
            analysis_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (report_id) REFERENCES medical_reports (id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS report_conversations (
            id {pk},
            report_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (report_id) REFERENCES medical_reports (id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_report_conversations_report_user ON report_conversations (report_id, user_id, id ASC)",
        f"""
        CREATE TABLE IF NOT EXISTS doctor_passports (
            id {pk},
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            appointment_date TEXT DEFAULT '',
            doctor_name TEXT DEFAULT '',
            reason_for_visit TEXT DEFAULT '',
            passport_content TEXT NOT NULL,
            pdf_filename TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_doctor_passports_user_created ON doctor_passports (user_id, created_at DESC, id DESC)",
        f"""
        CREATE TABLE IF NOT EXISTS share_grants (
            id {pk},
            user_id INTEGER NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            revoked_at TEXT DEFAULT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS share_items (
            id {pk},
            share_id INTEGER NOT NULL,
            record_type TEXT NOT NULL,
            record_id INTEGER NOT NULL,
            FOREIGN KEY (share_id) REFERENCES share_grants (id) ON DELETE CASCADE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS user_sessions (
            id {pk},
            user_id INTEGER NOT NULL,
            session_token_hash TEXT NOT NULL UNIQUE,
            user_agent TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            last_active_at TEXT NOT NULL,
            revoked_at TEXT DEFAULT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS security_audit_logs (
            id {pk},
            user_id INTEGER,
            event_type TEXT NOT NULL,
            status TEXT NOT NULL,
            details TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE SET NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS ai_quality_events (
            id {pk},
            user_id INTEGER NOT NULL,
            response_type TEXT NOT NULL,
            overall_status TEXT NOT NULL,
            grounding_status TEXT NOT NULL,
            completeness_status TEXT NOT NULL,
            safety_status TEXT NOT NULL,
            uncertainty_status TEXT NOT NULL,
            issue_categories TEXT DEFAULT '[]',
            actions_taken TEXT DEFAULT '[]',
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_ai_quality_events_user_created ON ai_quality_events (user_id, created_at DESC, id DESC)",
        f"""
        CREATE TABLE IF NOT EXISTS fhir_exports (
            id {pk},
            user_id INTEGER NOT NULL,
            included_count INTEGER NOT NULL,
            excluded_count INTEGER NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS fhir_pending_imports (
            preview_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            preview_json TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS fhir_imports (
            id {pk},
            user_id INTEGER NOT NULL,
            status TEXT NOT NULL,
            imported_count INTEGER NOT NULL,
            rejected_count INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS fhir_import_records (
            id {pk},
            import_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            resource_type TEXT NOT NULL,
            external_id TEXT NOT NULL,
            local_record_id INTEGER,
            provenance TEXT NOT NULL,
            FOREIGN KEY (import_id) REFERENCES fhir_imports (id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """,
    ]
