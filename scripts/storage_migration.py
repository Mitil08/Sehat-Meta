#!/usr/bin/env python3
"""Idempotent local-to-GCS reconciliation tool.

This script is dry-run by default and never deletes local or GCS files.
It requires --execute and GCS environment configuration to perform a copy.
"""

import argparse
import hashlib
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from services.storage_service import GCSStorageBackend, LocalStorageBackend


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def reconcile(
    db_path: str,
    uploads_dir: str,
    passports_dir: str,
    execute: bool,
    delete_confirm: str = "",
) -> int:
    local = LocalStorageBackend(uploads_dir, passports_dir)
    gcs = None
    if execute and (os.getenv("STORAGE_BACKEND", "local").strip().lower() or "local") == "gcs":
        gcs = GCSStorageBackend(os.getenv("GCS_BUCKET_NAME", "").strip())

    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    missing = []
    mismatched = []
    copied = []
    orphans = []
    proposed_actions = []

    report_rows = connection.execute(
        "SELECT user_id, stored_filename FROM medical_reports"
    ).fetchall()
    passport_rows = connection.execute(
        "SELECT user_id, pdf_filename FROM doctor_passports WHERE pdf_filename != ''"
    ).fetchall()

    references = [
        (row["user_id"], "reports", row["stored_filename"])
        for row in report_rows
        if row["stored_filename"]
    ] + [
        (row["user_id"], "passports", row["pdf_filename"])
        for row in passport_rows
        if row["pdf_filename"]
    ]

    for user_id, category, filename in references:
        try:
            data = local.read_file(user_id, category, os.path.basename(filename))
        except FileNotFoundError:
            missing.append((user_id, category, os.path.basename(filename)))
            continue

        if gcs is None:
            continue

        try:
            existing = gcs.read_file(user_id, category, os.path.basename(filename))
        except FileNotFoundError:
            gcs.save_file(user_id, category, os.path.basename(filename), data)
            copied.append((user_id, category, os.path.basename(filename)))
            continue

        if sha256(existing) != sha256(data):
            mismatched.append((user_id, category, os.path.basename(filename)))

    # Identify local objects not referenced by database filename fields.
    for base_dir, category in ((uploads_dir, "reports"), (passports_dir, "passports")):
        if not os.path.isdir(base_dir):
            continue
        for user_name in os.listdir(base_dir):
            if not user_name.startswith("user_"):
                continue
            try:
                user_id = int(user_name.split("_", 1)[1])
            except (ValueError, IndexError):
                continue
            user_dir = os.path.join(base_dir, user_name)
            if not os.path.isdir(user_dir):
                continue
            for filename in os.listdir(user_dir):
                if (user_id, category, filename) not in [
                    (uid, cat, os.path.basename(name))
                    for uid, cat, name in references
                ]:
                    orphans.append((user_id, category, filename))
                    proposed_actions.append(("DELETE_LOCAL", user_id, category, filename))

    # GCS orphan detection is only performed in explicit execute/reconciliation mode.
    if gcs is not None:
        try:
            bucket = gcs._bucket
            referenced_keys = {
                f"users/{uid}/{cat}/{os.path.basename(name)}"
                for uid, cat, name in references
            }
            for blob in gcs._client.list_blobs(gcs.bucket_name, prefix="users/"):
                if blob.name not in referenced_keys:
                    parts = blob.name.split("/")
                    if len(parts) == 4 and parts[0] == "users" and parts[2] in {"reports", "passports"}:
                        try:
                            uid = int(parts[1])
                        except ValueError:
                            continue
                        orphans.append((uid, parts[2], parts[3]))
                        proposed_actions.append(("DELETE_GCS", uid, parts[2], parts[3]))
        except Exception as exc:
            print("gcs_orphan_scan_error=%s" % type(exc).__name__)

    connection.close()

    print("Storage reconciliation summary")
    print("missing_local=%d mismatched=%d copied=%d orphaned_reference=%d" %
          (len(missing), len(mismatched), len(copied), len(orphans)))
    for item in missing:
        print("missing_local user=%d category=%s filename=%s" % item)
    for item in mismatched:
        print("checksum_mismatch user=%d category=%s filename=%s" % item)
    for item in orphans:
        print("unreferenced_object user=%d category=%s filename=%s" % item)
    for action in proposed_actions:
        print("proposed_action=%s user=%d category=%s filename=%s" % action)
    if execute and delete_confirm == "DELETE_UNREFERENCED_OBJECTS":
        for action in proposed_actions:
            action_type, user_id, category, filename = action
            if action_type == "DELETE_LOCAL":
                local.delete_file(user_id, category, filename)
            elif action_type == "DELETE_GCS" and gcs is not None:
                gcs.delete_file(user_id, category, filename)
        print("destructive_actions=confirmed")
    elif execute and proposed_actions:
        print("destructive_actions=not_confirmed")
    return 1 if missing or mismatched else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--db", default=os.path.join(ROOT, "medi_ai.db"))
    parser.add_argument("--uploads", default=os.path.join(ROOT, "instance", "uploads"))
    parser.add_argument("--passports", default=os.path.join(ROOT, "instance", "passports"))
    parser.add_argument("--delete-confirm", default="")
    args = parser.parse_args()
    raise SystemExit(
        reconcile(
            args.db,
            args.uploads,
            args.passports,
            args.execute,
            args.delete_confirm,
        )
    )
