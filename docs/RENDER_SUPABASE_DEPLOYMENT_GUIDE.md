# Render + Supabase Deployment Guide (Sehat Meta)

> [!IMPORTANT]
> **Billing & Approval Gate:** Creating paid Supabase or Render tiers, linking billing accounts, or deploying publicly requires explicit approval from the project/billing owner.

## 1. Architecture Overview
- **Render Web Service:** Hosts the monolithic Flask + Gunicorn application (`wsgi:app`, `gunicorn.conf.py`), serving both API routes and server-rendered Jinja2 templates (`templates/*.html`) + static assets (`static/`).
- **Supabase PostgreSQL:** Primary relational database connected via `DATABASE_URL` with `sslmode=require`.
- **Supabase Storage:** Private object storage (`STORAGE_BACKEND=supabase`) for user-scoped medical reports and Doctor Visit Passport PDFs (`users/<user_id>/<category>/<filename>`).
- **Vercel:** Not used (not appropriate for server-rendered Jinja2 + session-cookie/CSRF architecture).

## 2. Supabase Setup
1. **Create Project & Region:** Select a region close to your Render service region (e.g., `ap-south-1` / Mumbai or `us-east-1`).
2. **PostgreSQL Connection String & SSL:**
   - Obtain the PostgreSQL connection string from Supabase Project Settings -> Database.
   - Ensure `sslmode=require` is appended (e.g., `postgresql://postgres.<ref>:<password>@<host>:5432/postgres?sslmode=require`).
   - Never commit this URL to Git.
3. **Private Storage Bucket:**
   - In Supabase Storage, create a **private** bucket (e.g., `sehat-meta-private`).
   - **Public access must remain OFF.** Never generate public URLs for medical documents.
   - Obtain `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` (server-side secret only).

## 3. Database Migration Procedure
1. Set `DATABASE_URL` in a secure local or CI shell (never in `.env` committed to Git).
2. Run schema initialization/migrations safely:
   ```bash
   python scripts/schema_migrate.py
   ```
3. Verify all 15 application tables, foreign keys, and sequences exist before starting the web service.

## 4. Render Web Service Configuration
1. **Connect GitHub:** Connect `https://github.com/Mitil08/Sehat-Meta.git` (`main` branch).
2. **Runtime:** Docker (using `Dockerfile`) or Python 3.12 with:
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn -c gunicorn.conf.py wsgi:app`
3. **Health Check Path:** `/api/liveness` (readiness: `/api/readiness`).
4. **Required Environment Variables (Set in Render Dashboard):**
   - `APP_ENV=production`
   - `FLASK_ENV=production`
   - `FLASK_SECRET_KEY=<32+ byte random secret>`
   - `TRUST_PROXY_HEADERS=true`
   - `DATABASE_URL=<supabase-postgres-url-with-sslmode=require>`
   - `STORAGE_BACKEND=supabase`
   - `SUPABASE_URL=<https://your-project.supabase.co>`
   - `SUPABASE_SERVICE_ROLE_KEY=<server-side-service-role-key>`
   - `SUPABASE_STORAGE_BUCKET=<private-bucket-name>`
   - `AI_PROVIDER_ENABLED=false` (or `true` with `OPENAI_API_KEY` set)
   - Never set `OPENAI_BASE_URL` to `localhost` / Ollama in production.

## 5. Rollback
- **Application:** Roll back to the previous Render deploy revision in the Render Dashboard.
- **Database:** Restore from Supabase automated/manual backup before any schema change.
