# Production Deployment Guide

This guide describes implementation status and required manual Google Cloud actions.
It does not claim a deployment or external service is configured.

## Implemented locally

- Production configuration validation
- Gunicorn WSGI entry point
- Python 3.12 container
- PostgreSQL compatibility
- Optional GCS storage abstraction
- Liveness and readiness endpoints
- Docker health check

## Not implemented or not verified

- Real Cloud Run deployment
- Real Cloud SQL instance and migrations
- Real GCS bucket and IAM
- Secret Manager binding
- Artifact Registry configuration
- DNS and domain setup
- Production monitoring and alerting

## Required container configuration

Set `APP_ENV=production`, `PORT`, `DATABASE_URL`, `STORAGE_BACKEND=gcs`,
`GCS_BUCKET_NAME`, `FLASK_SECRET_KEY`, and optional AI/provider variables.
Do not place credential values in the container image.

Migrations must run separately from normal application startup.
