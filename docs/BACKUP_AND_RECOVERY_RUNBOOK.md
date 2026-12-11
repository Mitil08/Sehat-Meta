# Backup and Recovery Runbook

## Cloud SQL

- Enable automated backups.
- Enable point-in-time recovery only if required and approved.
- Test restore into a disposable database.
- Record RPO and RTO targets, not achieved guarantees.

## GCS

- Evaluate object versioning and retention.
- Reconcile database filename references before and after migration.
- Test synthetic object restore and account cleanup.

## Database restoration

1. Stop traffic or route to maintenance mode.
2. Restore the database to a disposable instance.
3. Run migration validation.
4. Run row-count, foreign-key, and sequence checks.
5. Promote only after independent verification.

## File restoration

1. Restore objects under the original user/category key namespace.
2. Verify checksums against an approved manifest.
3. Run reconciliation in dry-run mode first.

No destructive restoration was performed.
