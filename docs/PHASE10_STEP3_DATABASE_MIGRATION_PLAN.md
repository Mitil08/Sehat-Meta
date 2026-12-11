# Phase 10, Step 3 — Database Migration Plan (SQLite → PostgreSQL)

## 1. Existing Architecture & Table Inventory (15 Tables)
1. `users` (root account table)
2. `health_events` (`user_id` → `users.id ON DELETE CASCADE`)
3. `medical_reports` (`user_id` → `users.id ON DELETE CASCADE`)
4. `report_analysis` (`report_id` → `medical_reports.id`, `user_id` → `users.id`)
5. `report_conversations` (`report_id` → `medical_reports.id`, `user_id` → `users.id`)
6. `doctor_passports` (`user_id` → `users.id ON DELETE CASCADE`)
7. `share_grants` (`user_id` → `users.id ON DELETE CASCADE`)
8. `share_items` (`share_id` → `share_grants.id ON DELETE CASCADE`)
9. `user_sessions` (`user_id` → `users.id ON DELETE CASCADE`)
10. `security_audit_logs` (`user_id` → `users.id ON DELETE SET NULL`)
11. `ai_quality_events` (`user_id` → `users.id ON DELETE CASCADE`)
12. `fhir_exports` (`user_id` → `users.id ON DELETE CASCADE`)
13. `fhir_pending_imports` (`user_id` → `users.id ON DELETE CASCADE`, PK `TEXT`)
14. `fhir_imports` (`user_id` → `users.id ON DELETE CASCADE`)
15. `fhir_import_records` (`import_id` → `fhir_imports.id`, `user_id` → `users.id`)

## 2. SQLite → PostgreSQL Adaptations
- **Placeholders**: `?` (SQLite) → `%s` (PostgreSQL `psycopg2`).
- **Auto-increment PKs**: `INTEGER PRIMARY KEY AUTOINCREMENT` → `SERIAL PRIMARY KEY` (with `RETURNING id` on `INSERT` to populate `cursor.lastrowid`).
- **Foreign Keys**: `PRAGMA foreign_keys = ON` in SQLite; native/enforced by default in PostgreSQL.
- **Python Runtime Note**: Staged setup uses supported Python 3.12.
  `psycopg2-binary==2.9.10` should remain unmodified until compatibility is verified
  with the selected runtime.
