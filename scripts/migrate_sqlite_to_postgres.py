import argparse
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from services.db_service import get_schema_statements

ORDERED_TABLES = [
    "users",
    "health_events",
    "medical_reports",
    "report_analysis",
    "report_conversations",
    "doctor_passports",
    "share_grants",
    "share_items",
    "user_sessions",
    "security_audit_logs",
    "ai_quality_events",
    "fhir_exports",
    "fhir_pending_imports",
    "fhir_imports",
    "fhir_import_records",
]


def migrate_sqlite_to_postgres(sqlite_backup_path: str, postgres_url: str) -> dict[str, int]:
    if os.path.basename(sqlite_backup_path) == "medi_ai.db" and os.path.abspath(sqlite_backup_path) == os.path.abspath("medi_ai.db"):
        raise ValueError("Refusing to read directly from live medi_ai.db. Pass a backup copy path.")

    import psycopg2

    src = sqlite3.connect(f"file:{sqlite_backup_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    pg = psycopg2.connect(postgres_url)
    summary: dict[str, int] = {}

    try:
        cur = pg.cursor()
        for stmt in get_schema_statements(is_postgres=True):
            cur.execute(stmt)

        for table in ORDERED_TABLES:
            cur.execute(f"SELECT COUNT(*) FROM {table}")
            if cur.fetchone()[0] > 0:
                raise RuntimeError(f"Target PostgreSQL table '{table}' is already populated; refusing duplicate migration.")

            rows = src.execute(f"SELECT * FROM {table}").fetchall()
            if not rows:
                summary[table] = 0
                continue

            cols = list(rows[0].keys())
            placeholders = ", ".join(["%s"] * len(cols))
            col_list = ", ".join(cols)
            insert_sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders})"
            for row in rows:
                cur.execute(insert_sql, tuple(row[c] for c in cols))

            if "id" in cols:
                cur.execute(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), COALESCE((SELECT MAX(id) FROM {table}), 1), true)")

            cur.execute(f"SELECT COUNT(*) FROM {table}")
            pg_count = cur.fetchone()[0]
            if pg_count != len(rows):
                raise RuntimeError(f"Row count mismatch on {table}: sqlite={len(rows)}, postgres={pg_count}")
            summary[table] = pg_count

        pg.commit()
        return summary
    except Exception:
        pg.rollback()
        raise
    finally:
        src.close()
        pg.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Migrate Sehat Meta SQLite backup to PostgreSQL.")
    parser.add_argument("--sqlite-backup", required=True, help="Path to a SQLite backup file (not live medi_ai.db)")
    args = parser.parse_args()
    db_url = os.getenv("DATABASE_URL", "").strip()
    if not db_url:
        raise SystemExit("DATABASE_URL environment variable is required.")
    result = migrate_sqlite_to_postgres(args.sqlite_backup, db_url)
    print("Migration complete:", result)
