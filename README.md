# Sehat Meta

Sehat Meta is a healthcare information and personal-health organization companion.
It helps users organize health information, review medical documents, explore
source-grounded information, prepare for visits, manage privacy settings, and
monitor educational AI responses.

Sehat Meta is not a diagnostic system and does not replace a licensed healthcare
professional. It does not prescribe treatment or provide clinical validation.
Users should confirm medical decisions with qualified professionals.

## Problem Statement

Health records and visit information are often spread across documents,
conversations, and disconnected applications. Sehat Meta provides a local,
user-scoped interface for organizing those items and turning selected records
into useful summaries and preparation tools.

## Implemented Features

- **Health Timeline:** Create, review, update, and isolate personal timeline events.
- **Medical Report Reader:** Upload PDF or text reports, extract report text, and
  associate them with the authenticated user's account.
- **Verified Knowledge Engine:** Retrieve approved, source-grounded health
  information and report verification status.
- **Doctor Visit Passport:** Select health records, preview a visit passport,
  generate a PDF, download it, and manage it within the owning account.
- **Privacy Vault:** Export or delete user data, review account sharing,
  revoke sessions, and manage account-level privacy controls.
- **AI Quality Monitor:** Review response quality events and evaluation status.
- **FHIR R4 Interoperability:** Export synthetic or supported FHIR-compatible
  resources and preview or confirm compatible imports through the application
  implementation.
- **Responsive Interface:** Uses Flask templates and responsive CSS for desktop
  and mobile use.
- **Language Support:** UI and AI-facing workflows include English, Hindi,
  Telugu, and Tamil options where supported.

FHIR support is an application implementation, not FHIR certification and not a
verified integration with ABDM or a hospital system.

## Technology Stack

- Python 3.12
- Flask 3.1
- SQLite for local development
- PostgreSQL compatibility and migration tooling
- ReportLab and pypdf for PDF workflows
- OpenAI-compatible API client
- Ollama-compatible local AI configuration
- Google Cloud Storage optional backend
- Werkzeug security helpers
- pytest for tests

## Architecture Overview

The application uses a Flask entry point with service modules for database,
medical reports, passport generation, knowledge retrieval, location information,
FHIR handling, AI quality, AI providers, and file storage.

Local storage preserves report and passport files in user-scoped directories.
The storage abstraction also provides an optional GCS backend. GCS activation,
Google Cloud SQL deployment, production GCS credentials, and cloud migration
are not completed by this repository.

## Prerequisites

- Windows 10 or 11
- Python 3.12
- PowerShell
- Internet access for package installation
- Optional Ollama installation for local AI responses

## Windows Setup

From the repository root:

```bat
setup.bat
```

The setup script searches for Python 3.12, creates `.venv`, installs
`requirements.txt`, installs development requirements, and checks for Ollama.
The script may install Ollama or download the configured local model. Review
system changes before running setup on a managed device.

For an explicit setup:

```text
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

## Environment Configuration

Copy `.env.example` to `.env` and replace placeholders only for local or
approved deployment environments.

The example defines:

- `APP_ENV`
- `FLASK_DEBUG`
- `FLASK_HOST`
- `PORT`
- `FLASK_SECRET_KEY`
- `OPENAI_API_KEY`
- `OPENAI_BASE_URL`
- `OPENAI_CHAT_MODEL`
- `DATABASE_URL`
- `STORAGE_BACKEND`
- `GCS_BUCKET_NAME`

Keep real secrets outside source control. Never add the real `.env`, service
account keys, database credentials, or private certificates to Git.

Local Ollama use is optional for general application startup. API-backed AI
features require a compatible provider and approved configuration.

## Running Locally

After setup:

```bat
run_app.bat
```

The default local address is `http://127.0.0.1:5000`. Do not expose it publicly
without adding an authenticated production server and HTTPS configuration.

Alternatively:

```text
.venv\Scripts\python.exe app.py
```

## Running Tests

Install development dependencies and run the complete current-project suite:

```text
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest -q test_app.py test_storage_service.py
```

Tests use temporary databases and directories or mocked services. They do not
require real patient data or a live GCS bucket.

## Security and Privacy

- Authentication and ownership checks scope user data.
- CSRF protection covers unsafe state-changing routes.
- Passwords use Werkzeug password hashing.
- Stored share tokens are hashed.
- Local report and passport files are user-scoped.
- GCS support is private-object oriented, but bucket policy and IAM must be
  configured and verified externally before deployment.
- The Privacy Vault, exports, and account deletion should be reviewed before
  production use.

Do not upload real medical records to a public repository or cloud account
without authorization and appropriate privacy controls.

## Current Limitations

- Google Cloud SQL deployment is not completed.
- Google Cloud Storage production activation is not completed.
- External AI providers require explicit configuration and approved data handling.
- FHIR support is not certification or a verified external hospital integration.
- Local SQLite and filesystem storage are intended for local use, not durable
  multi-instance deployment.
- Clinical validation and production deployment are not claimed.
- Setup scripts are local Windows workflows; production containers and WSGI
  deployment configuration are still future work.

## Future Improvements

- Add a production WSGI server and deployment configuration.
- Add supported cloud database and storage configuration.
- Add stronger infrastructure and privacy review.
- Expand automated integration tests.
- Expand accessibility and browser compatibility testing.
- Add clinical review and governance before any clinical use.

## License

Sehat Meta is available under the MIT License. See [LICENSE](LICENSE).

## Contributors

See [CONTRIBUTORS.md](CONTRIBUTORS.md) for the initial contributor and
contribution guidelines.
