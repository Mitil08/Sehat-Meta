# Cloud Run Deployment Guide

## Build

```text
docker build -t <region>-docker.pkg.dev/<project>/<repository>/sehat-meta:<tag> .
```

## Required service settings

- Container port: injected `PORT`
- CPU and memory: set after load testing
- Minimum instances: start at zero unless warm-start requirements justify a higher value
- Maximum instances: set based on database and AI provider limits
- Concurrency: set conservatively
- Timeout: align with AI/report operations
- Invocation: public or restricted based on the approved access model
- Runtime service account: least privilege

## Required secrets/configuration

Bind Secret Manager values for:

- `FLASK_SECRET_KEY`
- `DATABASE_URL`
- `OPENAI_API_KEY` if AI provider features are enabled

Set `STORAGE_BACKEND=gcs`, `GCS_BUCKET_NAME`, `APP_ENV=production`, and
`TRUST_PROXY_HEADERS=true` in a reviewed runtime configuration.

Migrations must complete before traffic promotion.

No actual Cloud Run deployment or Google Cloud resource was created.
