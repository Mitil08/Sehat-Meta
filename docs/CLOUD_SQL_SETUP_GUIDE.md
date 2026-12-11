# Cloud SQL Setup Guide

## Manual actions

1. Create or select a Google Cloud project.
2. Enable Cloud SQL and required connectivity APIs.
3. Create a PostgreSQL instance in an approved region.
4. Create a restricted application database and user.
5. Configure private connectivity or a supported Cloud SQL connector.
6. Store the database credential in Secret Manager.
7. Configure backups, point-in-time recovery, maintenance, and alerting.
8. Grant the runtime service account only required Cloud SQL access.

No Cloud SQL resource was created or modified by this repository workflow.

## Application behavior

`DATABASE_URL` must use `postgresql://` or `postgres://`.
The application rejects missing, malformed, SQLite, or unsupported URLs in
production. `scripts/schema_migrate.py` is the controlled schema migration entry
point and must be tested against a disposable PostgreSQL database.
