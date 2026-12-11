# Production Readiness Summary

The current repository is a local-development application. It is not a
production-deployment package.

Before real deployment:

- Add a supported production WSGI server and deployment configuration.
- Keep secrets outside source control and use workload-managed credentials.
- Use durable private storage for reports and passport PDFs.
- Verify database migration and backup/recovery procedures.
- Configure production cookie, proxy, host, port, and request-limit settings.
- Verify AI-provider data handling and retention with the selected deployment.
- Perform infrastructure, security, privacy, and operational testing.

No production, clinical, FHIR, GCS, or Cloud SQL readiness is claimed.
