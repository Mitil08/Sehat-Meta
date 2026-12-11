# Sehat Meta — Phase 10, Step 2: Production Security Hardening

**Status:** Implemented and locally tested  
**Date:** 2026-12-11  
**Backup:** `upgrade_backups/phase10_step2_security_20261211_035553/`

## Files changed

- `app.py`
- `services/openai_service.py`
- `test_app.py`
- `.env.example`
- `.gitignore`
- `scripts/run_app.ps1`
- `templates/base.html`
- `static/css/styles.css`
- `static/js/app.js`
- `docs/PHASE10_STEP2_SECURITY_HARDENING.md` (new)

The backup contains the prior versions of all nine modified source/config/test files. Its contents were verified before editing; SHA-256 checks were used when creating each copy. No database schema, database contents, upload location, provider selection, or AI payload was changed. No deployment or dependency installation was performed.

## Security changes

### Runtime and secrets

- Added `APP_ENV` with supported values `development`, `test`, and `production`; `FLASK_ENV` remains supported as a compatibility fallback. Conflicting process-level values fail at startup.
- Production mode must be selected through the process environment, not only a `.env` file. In production, `.env` loading is skipped and `FLASK_SECRET_KEY` must be externally supplied and at least 32 bytes. No production key is generated, hardcoded, or printed.
- Development remains usable without a configured key: it receives a random, process-local development key. This key is intentionally not stable across restarts.
- Production cookies use `Secure`, `HttpOnly`, and `SameSite=Lax`. Development allows HTTP while retaining `HttpOnly` and `SameSite=Lax`.
- Template auto-reload is disabled in production. Debug mode is forced off there, and `python app.py` refuses to start the Flask development server in production.
- The Windows `scripts/run_app.ps1` explicitly starts in development mode, disables debug, binds to loopback, and refuses a production environment.

### Request and upload handling

- Flask now enforces a **26 MiB maximum request body**. API requests exceeding it receive a generic JSON `413` response; other requests receive a safe text response.
- Report uploads retain the existing **10 MiB** limit and PDF/TXT support. The route reads at most the limit plus one byte before rejecting an oversized file. Filename sanitization, generated storage names, ownership checks, and the existing `instance/uploads` location are unchanged.
- FHIR imports retain the existing **2 MiB** limit and read at most the limit plus one byte before validation. Audio uploads remain supported and are bounded by the overall request limit.
- Uploaded data remains outside the public `static` directory.
- `.gitignore` now excludes local database files, `instance/`, and manual `upgrade_backups/` snapshots.

### HTTP methods, headers, errors, and logs

- Logout is now a CSRF-protected POST. The existing sidebar control is a form/button with the existing visual treatment; GET no longer changes authentication state. Client-side memory cleanup still runs on form submit.
- Responses set `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and a deliberately limited CSP: `base-uri 'self'; form-action 'self'; frame-ancestors 'none'`.
- The CSP does not restrict scripts, styles, fonts, or images, preserving the existing inline code and external resources. It is a limited hardening policy, not a full XSS defense.
- HTTPS/HSTS headers were not added because production proxy/HTTPS termination configuration has not been implemented or verified.
- Unhandled production exceptions return a generic error. Production application and AI-provider failure logging uses fixed messages without exception contents or tracebacks; development retains detailed tracebacks.
- AI provider behavior and data payloads were not changed. The raw TTS exception warning is replaced with a generic message only in production.

## Environment variables and startup

### Local development

`scripts/run_app.ps1` sets `APP_ENV=development`, `FLASK_ENV=development`, `FLASK_DEBUG=false`, `FLASK_HOST=127.0.0.1`, and a default `PORT=5000`. It retains the existing local Ollama startup behavior. It will not run when either environment mode is explicitly non-development.

From the project directory:

```powershell
.\scripts\run_app.ps1
```

The updated `.env.example` contains only safe placeholders and local-development settings. The script’s existing generated `.env` uses the non-secret `ollama` API-key placeholder for local Ollama. The app does not print secret values.

### Production configuration requirements

- Set `APP_ENV=production` in the process environment.
- Supply `FLASK_SECRET_KEY` through a secret manager or equivalent protected runtime injection. It must contain at least 32 bytes; generate a random value such as with Python’s `secrets.token_urlsafe(48)`. Do not place it in source, `.env.example`, a container image, or logs.
- `OPENAI_API_KEY` is needed when the AI service is used. `OPENAI_BASE_URL`, `OPENAI_CHAT_MODEL`, `OPENAI_TRANSCRIBE_MODEL`, `OPENAI_TTS_MODEL`, and `OPENAI_TTS_VOICE` retain their existing provider behavior and defaults.
- Do not use `python app.py` in production. A production WSGI server, container entrypoint, Cloud Run port/bind configuration, and managed storage are still outstanding; this step intentionally does not add or deploy them.

## Test results

Tests were run against the existing test fixture, which uses a temporary SQLite database per test. The project database was inspected read-only and was not used for test writes.

| Check | Command | Result |
|---|---|---|
| Full Python suite | `.\.venv\Scripts\python.exe -W error::ResourceWarning -m unittest -v` | **PASS** — 55 tests, 20.138 seconds; no failures or resource warnings. |
| Python compilation | `.\.venv\Scripts\python.exe -c "from pathlib import Path; files=[p for p in Path('.').rglob('*.py') if not any(part in {'.venv','__pycache__','upgrade_backups'} for part in p.parts)]; [compile(p.read_text(encoding='utf-8'), str(p), 'exec') for p in files]; print('Compiled', len(files), 'Python source files without writing bytecode')"` | **PASS** — 9 source files compiled in memory. |
| JavaScript syntax | `node --check .\static\js\app.js` | **PASS** — exit code 0. |
| Dependency consistency | `.\.venv\Scripts\python.exe -m pip check` | **PASS** — no broken requirements found; this is not a CVE scan. |
| SQLite integrity | Read-only `sqlite3.connect("file:medi_ai.db?mode=ro", uri=True)` and `PRAGMA integrity_check` | **PASS** — `ok`. |
| SQLite foreign keys | Same read-only connection and `PRAGMA foreign_key_check` | **PASS** — 0 violations. |
| Windows startup script syntax | Parse `scripts/run_app.ps1` as a PowerShell script block without executing it | **PASS**. |

Focused coverage added or updated for missing/weak production secrets, development startup, production cookie flags, response headers, oversized requests/reports, valid TXT/PDF uploads, CSRF-protected logout, safe production errors/logging, and existing authentication/Vault workflows. The full suite also passed existing Timeline, Report Reader, Passport/PDF, FHIR, AI quality, chat, language, and account/export/deletion cases.

## Remaining risks and next step

- **Not production-ready:** the app still uses local SQLite and local upload/PDF directories. Cloud Run durability and multi-instance consistency are unresolved.
- Historical versions of this report used Python 3.9. The staged setup now selects supported Python 3.12 for local reproducibility.
- A production WSGI server, Cloud Run/container configuration, Cloud SQL migrations, Cloud Storage integration, backup/restore drills, and deployment monitoring are still required.
- Third-party AI provider data retention, region, contractual terms, and authorization for health-data processing were not verified. No new provider was selected and no real health data was sent by these tests.
- Login rate limiting, explicit session expiry, verified deletion of stored files, and browser `localStorage` retention remain outstanding.
- Deployment proxy/access logs must be checked for `/share/<token>` URLs. The Flask application does not intentionally log share tokens, but infrastructure access-log behavior is not configured here.
- No CVE scan, penetration test, clinical validation, regulatory assessment, or production deployment was performed.

**Step 2 outcome:** Ready to proceed to Step 3 as the next implementation phase, but **not** ready for production deployment. Step 3 should address the runtime, durable database/file storage, and recovery blockers before any real health records are hosted.
