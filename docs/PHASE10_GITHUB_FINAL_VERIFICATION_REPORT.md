# Public Verification Summary

## Automated Tests

The staged source is intended to run with Python 3.12 and the pinned runtime
and test requirements. Tests use temporary databases and directories or mocked
services; they do not use original user data or live cloud resources.

Run:

```text
python -m pip install -r requirements.txt
python -m pip install -r requirements-dev.txt
python -m pytest -q test_app.py test_storage_service.py
python -m compileall -q app.py services scripts test_app.py test_storage_service.py
```

## Validation Scope

Automated coverage includes application workflows, storage safety, synthetic
database failures, passport/report handling, authentication, CSRF, FHIR
parsing, and location URL handling.

The isolated local smoke test verified public pages, static assets, synthetic
registration/login, a safe authenticated route, and CSRF rejection.

This summary does not claim production readiness, clinical validation, FHIR
certification, GCS readiness, or Cloud SQL readiness.

## Pre-Commit Remediation

### External Website URLs

`services/location_service.py` now validates external website values and accepts
only absolute `http` or `https` URLs with a network location. URLs containing
credentials, unsafe schemes, relative references, or missing hosts are rejected.

`app.py` also validates place website values before rendering, so mocked or
unexpected location providers cannot bypass the service-side check.

Regression tests cover HTTP and HTTPS acceptance and rejection of
`javascript`, `data`, `ftp`, `file`, protocol-relative, and credential-bearing URLs.

### Gitignore Additions

The ignore file now also excludes:

- `*.sqlite3-wal`
- `*.sqlite3-shm`
- `*.crt`
- `*.cer`
- `*.der`

Existing exclusions for environment variants, virtual environments, databases,
backups, PDFs, ZIPs, private keys, caches, and visual evidence are preserved.

### Documentation Decisions

- `docs/PHASE10_GITHUB_SECURITY_AUDIT.md` was rewritten as a concise public
  security summary. The historical internal audit data was removed.
- `docs/PHASE10_PRODUCTION_READINESS_AUDIT.md` was rewritten as a concise
  public production-readiness summary with no production or clinical claim.
- `docs/PHASE10_GITHUB_FINAL_VERIFICATION_REPORT.md` was rewritten as a concise
  public verification summary. Internal backup names and machine-specific
  implementation details were removed.

Technical migration and storage documentation remains public because it
documents source behavior and limitations directly relevant to maintainers.

### Final Pre-Commit Verification

- Complete test suite: 87 passed.
- Python compilation: 15 source files compiled in memory.
- JavaScript syntax: passed.
- Dependency consistency: `pip check` reported no broken requirements.
- Secret-pattern, private-path, and forbidden-artifact scans: no live secrets,
  private paths, databases, PDFs, ZIPs, private keys, caches, or runtime data found.
- Git branch: `main`.
- Tracked files: 0.
- Untracked files: 52.
- Staged changes: none.
- Commits: 0.
- Remotes: none.
