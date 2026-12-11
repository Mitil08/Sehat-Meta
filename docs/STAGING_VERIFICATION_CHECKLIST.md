# Sehat Meta — Staging Verification Checklist

Use **synthetic test accounts and synthetic documents only**. Never use real patient records.

## 1. Startup & Health
- [ ] Application starts under Gunicorn (`gunicorn -c gunicorn.conf.py wsgi:app`) with `APP_ENV=production`, `FLASK_ENV=production`.
- [ ] `GET /api/liveness` returns `200` (`{"status":"alive"}`).
- [ ] `GET /api/readiness` returns `200` (`{"checks":{"database":"ready","storage":"ready"},"status":"ready"}`).
- [ ] `GET /api/readiness` returns non-200 when database or storage is unavailable.

## 2. Authentication, Sessions & CSRF
- [ ] Registration (`/register`) creates a new synthetic user.
- [ ] Login (`/login`) and logout (`/logout`) work and clear session state.
- [ ] Session persists across requests.
- [ ] POST requests without a valid CSRF token are rejected (`400`/`403`).
- [ ] Unauthorized access to another user's reports/passports is rejected (`403`/`404`).

## 3. Core Features
- [ ] **Health Timeline:** Create, view, and persist synthetic health events.
- [ ] **Report Reader:** Upload synthetic PDF, verify storage in private bucket, download with ownership check, and delete.
- [ ] **Verified Knowledge Engine:** Query health information; verify safe fallback when AI provider is disabled/unavailable.
- [ ] **Doctor Visit Passport PDF:** Generate, download, and verify persistence.
- [ ] **Privacy Vault:** Create share grant, verify consent, revoke share grant.
- [ ] **AI Quality Monitor:** Page loads and records metadata without sensitive content.
- [ ] **FHIR R4 Import/Export Preview:** Preview export and import with synthetic bundle.
- [ ] **Account Deletion:** Deletes user record and user-scoped storage objects (`users/<id>/...`).

## 4. Resilience & Failure Modes
- [ ] Application restart preserves database and storage objects.
- [ ] Simulated network/storage failure returns safe error without leaking secrets or stack traces.
