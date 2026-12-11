import argparse
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from services.db_service import get_schema_statements, is_postgres_url, open_db_connection


SCHEMA_VERSION = 1


def migrate(database_url: str = "", sqlite_path: str = "") -> int:
    if database_url:
        os.environ["DATABASE_URL"] = database_url
        is_postgres = is_postgres_url(database_url)
    else:
        is_postgres = False
        if not sqlite_path:
            raise RuntimeError("sqlite_path is required when DATABASE_URL is absent.")

    connection = open_db_connection(sqlite_path, database_url or None)
    try:
        marker_pk = "TEXT PRIMARY KEY" if is_postgres else "TEXT PRIMARY KEY"
        connection.execute(
            f"CREATE TABLE IF NOT EXISTS schema_migrations "
            f"(version {marker_pk}, applied_at TEXT NOT NULL)"
        )
        row = connection.execute(
            "SELECT version FROM schema_migrations WHERE version = ?",
            (str(SCHEMA_VERSION),),
        ).fetchone()
        if row:
            connection.commit()
            return SCHEMA_VERSION

        for statement in get_schema_statements(is_postgres=is_postgres):
            connection.execute(statement)

        now = "CURRENT_TIMESTAMP" if is_postgres else "datetime('now')"
        if is_postgres:
            connection.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (str(SCHEMA_VERSION), now),
            )
        else:
            connection.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, datetime('now'))",
                (str(SCHEMA_VERSION),),
            )
        connection.commit()
        return SCHEMA_VERSION
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", default="")
    parser.add_argument("--sqlite", default=os.path.join(ROOT, "medi_ai.db"))
    args = parser.parse_args()
    try:
        print("schema_version=%d" % migrate(args.database_url, args.sqlite))
    except Exception as exc:
        raise SystemExit(str(exc))
