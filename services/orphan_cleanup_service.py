import json
import os
import tempfile
from datetime import datetime, timezone
from typing import Iterable, Optional

from services.storage_service import StorageError


ALLOWED_CATEGORIES = {"reports", "passports"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class OrphanCleanupManifest:
    def __init__(self, manifest_path: str) -> None:
        self.manifest_path = manifest_path
        os.makedirs(os.path.dirname(manifest_path), exist_ok=True)

    def _read(self) -> dict:
        if not os.path.exists(self.manifest_path):
            return {"entries": []}
        try:
            with open(self.manifest_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
                raise StorageError("Orphan cleanup manifest has an invalid format.")
            return data
        except json.JSONDecodeError as exc:
            raise StorageError("Orphan cleanup manifest is corrupted.") from exc

    def _write(self, data: dict) -> None:
        directory = os.path.dirname(self.manifest_path)
        os.makedirs(directory, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(prefix="manifest_", suffix=".json", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.manifest_path)
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    @staticmethod
    def validate_entry(entry: dict) -> bool:
        if not isinstance(entry, dict):
            return False
        try:
            user_id = int(entry["user_id"])
            if user_id < 1:
                return False
        except (KeyError, TypeError, ValueError):
            return False
        if entry.get("category") not in ALLOWED_CATEGORIES:
            return False
        if entry.get("backend") not in {"local", "gcs"}:
            return False
        key = str(entry.get("object_key") or "").strip()
        if not key or "/" in key or "\\" in key or ".." in key:
            return False
        if entry.get("status") not in {"pending", "retrying", "resolved"}:
            return False
        return True

    def record(
        self,
        backend: str,
        user_id: int,
        category: str,
        object_key: str,
        reason: str,
    ) -> bool:
        safe_key = str(object_key or "").strip()
        entry = {
            "backend": backend,
            "user_id": int(user_id),
            "category": category,
            "object_key": safe_key,
            "reason": str(reason or "storage cleanup failed")[:500],
            "created_at": _utc_now(),
            "status": "pending",
            "retry_count": 0,
            "last_retry_at": None,
            "last_retry_result": None,
        }
        if not self.validate_entry(entry):
            raise StorageError("Refusing to record an invalid orphan-cleanup entry.")

        data = self._read()
        for existing in data["entries"]:
            if (
                existing.get("backend") == backend
                and existing.get("user_id") == int(user_id)
                and existing.get("category") == category
                and existing.get("object_key") == safe_key
                and existing.get("status") in {"pending", "retrying", "resolved"}
            ):
                if existing.get("status") == "resolved":
                    return False
                existing["reason"] = str(reason or existing.get("reason") or "")[:500]
                existing["last_retry_at"] = _utc_now()
                existing["last_retry_result"] = "record_updated"
                self._write(data)
                return False
        data["entries"].append(entry)
        self._write(data)
        return True

    def retry(
        self,
        storage,
        protected_keys: Optional[Iterable[tuple[int, str, str]]] = None,
        user_id: Optional[int] = None,
    ) -> dict:
        protected = set(protected_keys or [])
        data = self._read()
        data_changed = False
        recovered = 0
        remaining = 0

        for entry in list(data["entries"]):
            if not self.validate_entry(entry):
                continue
            if entry["status"] == "resolved":
                continue
            if user_id is not None and int(entry["user_id"]) != int(user_id):
                continue
            backend_name = "gcs" if storage.__class__.__name__ == "GCSStorageBackend" else "local"
            if entry["backend"] != backend_name:
                entry["last_retry_at"] = _utc_now()
                entry["last_retry_result"] = "skipped_backend_mismatch"
                data_changed = True
                continue

            key_id = (int(entry["user_id"]), entry["category"], entry["object_key"])
            if key_id in protected:
                entry["status"] = "pending"
                entry["last_retry_at"] = _utc_now()
                entry["last_retry_result"] = "skipped_protected"
                data_changed = True
                continue

            entry["status"] = "retrying"
            entry["retry_count"] = int(entry.get("retry_count") or 0) + 1
            entry["last_retry_at"] = _utc_now()
            try:
                deleted = storage.delete_file(
                    int(entry["user_id"]),
                    entry["category"],
                    entry["object_key"],
                )
                if deleted or not storage.exists(
                    int(entry["user_id"]),
                    entry["category"],
                    entry["object_key"],
                ):
                    entry["status"] = "resolved"
                    entry["resolved_at"] = _utc_now()
                    entry["last_retry_result"] = "resolved"
                    recovered += 1
                else:
                    entry["status"] = "pending"
                    entry["last_retry_result"] = "remains_present"
                    remaining += 1
            except Exception as exc:
                entry["status"] = "pending"
                entry["last_retry_result"] = "retry_failed"
                entry["reason"] = str(exc)[:500]
                remaining += 1
            data_changed = True

        if data_changed:
            self._write(data)
        return {"recovered": recovered, "remaining": remaining}
