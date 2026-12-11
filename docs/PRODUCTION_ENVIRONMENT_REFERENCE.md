# Production Environment Reference

## Required production variables

- `APP_ENV=production`
- `FLASK_SECRET_KEY`: at least 32 bytes and not a placeholder
- `DATABASE_URL`: PostgreSQL URL with credentials and database name
- `STORAGE_BACKEND=gcs`
- `GCS_BUCKET_NAME`
- `PORT`: supplied by the runtime

## Optional variables

- `AI_PROVIDER_ENABLED`
- `OPENAI_API_KEY`
- `OPENAI_BASE_URL`
- `OPENAI_CHAT_MODEL`
- `OPENAI_TRANSCRIBE_MODEL`
- `OPENAI_TTS_MODEL`
- `OPENAI_TTS_VOICE`
- `OPENAI_REQUEST_TIMEOUT_SECONDS`
- `AI_ALLOW_TTS_FALLBACK`
- `TRUST_PROXY_HEADERS`
- `DATABASE_CONNECT_TIMEOUT_SECONDS`
- `DATABASE_APPLICATION_NAME`
- `GUNICORN_WORKERS`
- `GUNICORN_TIMEOUT_SECONDS`
- `GUNICORN_GRACEFUL_TIMEOUT_SECONDS`

Use Secret Manager or an equivalent runtime secret mechanism. Never commit
secret values or put credentials in Docker build arguments.
