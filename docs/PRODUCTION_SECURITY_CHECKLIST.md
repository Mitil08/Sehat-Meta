# Production Security Checklist

- [ ] Secret Manager contains the secret key and database credential.
- [ ] Production database URL is PostgreSQL.
- [ ] Storage backend is GCS and local fallback is not enabled.
- [ ] GCS bucket has public-access prevention and uniform bucket-level access.
- [ ] Runtime service account has least-privilege IAM.
- [ ] AI provider data handling is approved.
- [ ] TTS fallback is disabled unless explicitly authorized.
- [ ] Secure cookies and proxy headers are configured.
- [ ] CSRF and ownership checks remain enabled.
- [ ] Upload limits and filename validation remain active.
- [ ] Health documents are excluded from public routes and logs.
- [ ] Share-token expiry, revocation, and audit handling are reviewed.
- [ ] Browser-sensitive state is cleared on logout.
- [ ] Logs exclude payloads, credentials, share tokens, and session identifiers.
- [ ] Backup and restore procedures are tested with synthetic data.
