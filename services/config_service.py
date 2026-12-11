import os
import re
from dataclasses import dataclass
from urllib.parse import urlparse


PLACEHOLDER_SECRET_VALUES = {
    "",
    "change-me",
    "replace-me",
    "replace-with-local-provider-key",
    "test-secret",
    "development-secret",
}


class ProductionConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProductionConfig:
    database_url: str
    storage_backend: str
    gcs_bucket_name: str
    ai_enabled: bool


def _env_bool(name: str, default: bool = False, environ: dict[str, str] | os._Environ[str] | None = None) -> bool:
    source = os.environ if environ is None else environ
    value = source.get(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ProductionConfigError(f"{name} must be a boolean.")


def validate_postgres_url(url: str) -> str:
    if not url:
        raise ProductionConfigError("DATABASE_URL is required in production.")
    parsed = urlparse(url)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ProductionConfigError("DATABASE_URL must use postgres or postgresql.")
    if not parsed.hostname:
        raise ProductionConfigError("DATABASE_URL is missing a database host.")
    if parsed.username is None or parsed.password is None:
        raise ProductionConfigError("DATABASE_URL must include database credentials.")
    if not parsed.path or parsed.path == "/":
        raise ProductionConfigError("DATABASE_URL must include a database name.")
    return url


def validate_production_config(environ: dict[str, str] | os._Environ[str] = os.environ) -> ProductionConfig:
    secret = str(environ.get("FLASK_SECRET_KEY", "")).strip()
    normalized_secret = secret.lower()
    if len(secret.encode("utf-8")) < 32:
        raise ProductionConfigError("FLASK_SECRET_KEY must contain at least 32 bytes.")
    if normalized_secret in PLACEHOLDER_SECRET_VALUES or re.search(r"(?:change|replace|placeholder|test)[-_ ]*me", normalized_secret):
        raise ProductionConfigError("FLASK_SECRET_KEY must not use a placeholder value.")

    database_url = validate_postgres_url(str(environ.get("DATABASE_URL", "")).strip())

    storage_backend = str(environ.get("STORAGE_BACKEND", "")).strip().lower()
    if storage_backend not in {"gcs", "local"}:
        raise ProductionConfigError("STORAGE_BACKEND must be explicitly set to gcs or local.")
    gcs_bucket_name = str(environ.get("GCS_BUCKET_NAME", "")).strip()
    if storage_backend == "gcs" and not gcs_bucket_name:
        raise ProductionConfigError("GCS_BUCKET_NAME is required when STORAGE_BACKEND=gcs.")
    if storage_backend == "local":
        raise ProductionConfigError("Local storage is not valid for production Cloud Run.")

    ai_enabled = _env_bool("AI_PROVIDER_ENABLED", False, environ)
    _env_bool("TRUST_PROXY_HEADERS", False, environ)
    if ai_enabled:
        api_key = str(environ.get("OPENAI_API_KEY", "")).strip()
        base_url = str(environ.get("OPENAI_BASE_URL", "")).strip()
        if not api_key or normalized_placeholder(api_key):
            raise ProductionConfigError("OPENAI_API_KEY is required when AI_PROVIDER_ENABLED=true.")
        if base_url:
            parsed = urlparse(base_url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ProductionConfigError("OPENAI_BASE_URL must be a valid HTTP or HTTPS URL.")

    return ProductionConfig(
        database_url=database_url,
        storage_backend=storage_backend,
        gcs_bucket_name=gcs_bucket_name,
        ai_enabled=ai_enabled,
    )


def normalized_placeholder(value: str) -> bool:
    normalized = value.strip().lower()
    return normalized in PLACEHOLDER_SECRET_VALUES or "replace" in normalized or "placeholder" in normalized
