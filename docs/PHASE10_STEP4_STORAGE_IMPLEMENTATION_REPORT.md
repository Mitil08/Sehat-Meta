# Phase 10 - Step 4: Storage Abstraction Implementation

# Phase 10 - Step 4C: Storage Safety Remediation

## Backup

- Pre-edit backup: `upgrade_backups/phase10_step4_storage_20261211_064430/`
- Step 4C pre-edit backup: `upgrade_backups/phase10_step4c_safety_20261211_065600/`

## Files Changed

- `services/storage_service.py`
- `app.py`
- `.env.example`
- `requirements.txt`
- `test_storage_service.py`
- `test_app.py`
- `scripts/storage_migration.py`

## Storage Interface

The storage service provides save, read, delete, existence, and user-category cleanup operations:

- `LocalStorageBackend` preserves `instance/uploads/user_<id>/` for reports and
  `instance/passports/user_<id>/` for passport PDFs.
- `GCSStorageBackend` uses private GCS object keys:
  `users/<numeric-user-id>/<reports|passports>/<generated-filename>`.
- Object names contain no names, email addresses, titles, or other personal
  information. Database filenames remain unchanged.
- GCS is imported only when the `gcs` backend is selected. Local mode does not
  initialize a GCS client.

The report and passport routes read and write storage bytes through the abstraction.
Account deletion removes both report and passport objects before deleting the account.

## Configuration

Set `STORAGE_BACKEND=local` for the default behavior. GCS deployment requires:

- `STORAGE_BACKEND=gcs`
- `GCS_BUCKET_NAME=<existing-private-bucket>`
- Application Default Credentials or workload identity

No GCS bucket was created and no credentials were requested or stored.
GCS objects are never made public and this implementation sets no public ACL.

## Privacy Vault and FHIR

Privacy Vault ZIP exports and FHIR JSON workflows remain in-memory and do not
require storage abstraction integration. Their future behavior remains unchanged.

## Verification

- Step 4C current-project pytest suite: `72 passed` (`test_app.py` and
  `test_storage_service.py`).
- Step 4C Python compilation: passed (`app.py`, `services/`, `scripts/`,
  `test_app.py`, and `test_storage_service.py`).
- Step 4C JavaScript syntax: passed for `static/js/app.js`.
- Step 4C `pip check`: passed with no broken requirements.
- Step 4C SQLite `PRAGMA integrity_check`: `ok`.
- Step 4C SQLite `PRAGMA foreign_key_check`: no violations.
- Current-project pytest suite: `64 passed` (`test_app.py` and
  `test_storage_service.py`).
- Repository-wide bare pytest discovery was not usable because it recursively
  collected historical `upgrade_backups/*/test_app.py` modules as duplicate
  `test_app` modules and produced 21 import-mismatch collection errors.
- Python compilation: passed (`app.py`, `services/`, `test_app.py`, and
  `test_storage_service.py`).
- JavaScript syntax: passed for `static/js/app.js`.
- `pip check`: passed with no broken requirements.
- SQLite `PRAGMA integrity_check`: `ok`.
- SQLite `PRAGMA foreign_key_check`: no violations.

## Security Considerations

- Local paths are restricted to a known category and sanitized basename.
- GCS keys are numeric-user-scoped and contain only category and generated
  filenames.
- GCS uploads, reads, deletes, and account cleanup use server-side auth.
- No public ACL or public bucket policy is created by this implementation.
- No credential values are written to configuration or logs.
- Existing authentication, ownership checks, CSRF checks, upload limits, and
  file validation remain in place.

## Known Limitations

- GCS was not initialized and no real object operations were attempted.
- The optional package is pinned but is not required to be installed in local
  mode; local tests do not require it.
- Existing GCS objects are not migrated from local storage. Migration requires
  a separately reviewed operational step.
- Report and passport database filename fields retain their existing names.

## Real GCS Activation Steps

1. Provision and configure a private GCS bucket outside this application.
2. Configure Application Default Credentials or workload identity.
3. Install `google-cloud-storage==2.18.0`.
4. Set `STORAGE_BACKEND=gcs` and `GCS_BUCKET_NAME`.
5. Verify IAM, bucket uniform access, no public access, and object encryption
   policy.
6. Perform a controlled migration and end-to-end storage test with synthetic
   files only.

## Step 4C Remediation

### Addressed Findings

1. Account deletion now completes storage category cleanup before database
   deletion. A category failure returns HTTP 500 and leaves the account
   available for a safe retry. Partial GCS/local cleanup is not hidden.
2. Report deletion and passport deletion retain a copy before storage removal
   and attempt restoration if database deletion fails. Report uploads and
   passport generation compensate newly written objects on database failure.
3. Both backends reject existing target names by default and only overwrite
   when an explicit `overwrite=True` option is used.
4. Local deletion throws on filesystem deletion failure. GCS bulk deletion
   throws on partial failure and verifies that no matching objects remain.
5. Both backends verify a SHA-256 checksum after writes and expose
   `verify_file()`. GCS generation-match is requested when available.
6. `scripts/storage_migration.py` provides a dry-run-by-default,
   idempotent reconciliation design. It reports missing local files and
   checksum mismatches; no delete or migration operation is performed unless
   `--execute` is explicitly supplied.

No database schema change was required. The account deletion state remains
implicit: storage is cleaned first, database deletion follows, and repeated
requests retry category cleanup safely. A database commit failure after storage
success can leave storage empty while the account row remains; a later retry
can complete database deletion because cleanup operations are non-destructive
for already-removed objects.

### Remediation Limitations

- GCS activation remains blocked pending real private-bucket IAM and public-
  access verification.
- The migration tool does not perform live GCS operations in this task and
  does not yet maintain a persistent orphan-cleanup manifest.
- Checksum values are not stored in the database. Verification is performed
  after writes and during reconciliation against source local bytes.
- Local `overwrite=True` remains available for explicitly authorized
  operational code.
- Explicit overwrite operations preserve a pre-write copy and restore it after
  checksum mismatch. Rollback failures are recorded in the orphan manifest.

### 4D Orphan and Reconciliation Safety

- Failed writes and compensation operations can create records in
  `instance/cleanup/orphan_cleanup.json`. The manifest uses atomic JSON writes,
  validates user/category/object values, and does not store file contents or
  credentials.
- Repeated manifest entries are deduplicated. Resolved entries are retained
  but skipped by later retries.
- The authenticated `/api/vault/retry-orphan-cleanup` route retries cleanup
  only for the signed-in user's manifest entries while protecting currently
  referenced report/passport filenames.
- Local filesystem manifests are not durable across ephemeral Cloud Run
  instances and are not a distributed recovery mechanism.
- Reconciliation remains dry-run by default. Destructive local deletion requires
  `--delete-confirm DELETE_UNREFERENCED_OBJECTS`; it is not enabled by
  `--execute` alone.

### Local Mode and GCS Status

Local mode remains the default and local report/passport compatibility remains
preserved. GCS is still not production-ready and was never initialized or
connected during this remediation.
