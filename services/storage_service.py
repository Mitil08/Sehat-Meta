import os
import shutil
import hashlib
from typing import Optional

ORPHAN_MANIFEST_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "instance",
    "cleanup",
    "orphan_cleanup.json",
)

def _record_orphan(backend: str, user_id: int, category: str, filename: str, reason: str) -> None:
    from services.orphan_cleanup_service import OrphanCleanupManifest
    OrphanCleanupManifest(ORPHAN_MANIFEST_PATH).record(
        backend, user_id, category, filename, reason
    )


ALLOWED_STORAGE_CATEGORIES = {"reports", "passports"}


class StorageError(RuntimeError):
    """Raised when a storage operation fails or receives invalid parameters."""


def _validate_category(category: str) -> str:
    if category not in ALLOWED_STORAGE_CATEGORIES:
        raise StorageError(f"Unsupported storage category: {category}")
    return category


def _sanitize_filename(filename: str) -> str:
    raw = str(filename or "").strip()
    if not raw or ".." in raw or "/" in raw or "\\" in raw:
        raise StorageError("Invalid or unsafe filename.")
    cleaned = os.path.basename(raw)
    if not cleaned or cleaned in {".", ".."}:
        raise StorageError("Invalid or unsafe filename.")
    return cleaned


class LocalStorageBackend:
    """Preserves instance/uploads/user_<id>/ and instance/passports/user_<id>/."""

    def __init__(self, uploads_dir: str, passports_dir: str) -> None:
        self.uploads_dir = uploads_dir
        self.passports_dir = passports_dir

    def _user_dir(self, user_id: int, category: str) -> str:
        _validate_category(category)
        base = self.uploads_dir if category == "reports" else self.passports_dir
        return os.path.join(base, f"user_{int(user_id)}")

    def _file_path(self, user_id: int, category: str, filename: str) -> str:
        safe_name = _sanitize_filename(filename)
        return os.path.join(self._user_dir(user_id, category), safe_name)

    def save_file(
        self,
        user_id: int,
        category: str,
        filename: str,
        data: bytes,
        overwrite: bool = False,
    ) -> str:
        path = self._file_path(user_id, category, filename)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        existed_before = os.path.exists(path)
        previous_data = None
        if existed_before:
            try:
                with open(path, "rb") as handle:
                    previous_data = handle.read()
            except OSError as exc:
                raise StorageError("Unable to preserve existing local file before write.") from exc
        mode = "wb" if overwrite else "xb"
        try:
            with open(path, mode) as handle:
                handle.write(data)
        except FileExistsError as exc:
            raise StorageError("A file already exists at the requested storage name.") from exc
        except OSError as exc:
            raise StorageError("Unable to store file locally.") from exc
        expected_sha256 = hashlib.sha256(data).hexdigest()
        if not self.verify_file(user_id, category, os.path.basename(path), expected_sha256):
            if existed_before:
                if previous_data is None:
                    _record_orphan(
                        "local", user_id, category, os.path.basename(path),
                        "overwrite checksum mismatch and previous data unavailable",
                    )
                    raise StorageError("Local overwrite verification failed and could not be restored.")
                try:
                    with open(path, "wb") as handle:
                        handle.write(previous_data)
                    previous_sha = hashlib.sha256(previous_data).hexdigest()
                    if not self.verify_file(user_id, category, os.path.basename(path), previous_sha):
                        raise StorageError("Restored local file verification failed.")
                except Exception as exc:
                    _record_orphan(
                        "local", user_id, category, os.path.basename(path),
                        "overwrite checksum mismatch and rollback failed",
                    )
                    raise StorageError("Local overwrite verification failed and rollback was recorded.") from exc
                raise StorageError("Local overwrite write verification failed; previous file restored.")
            try:
                os.remove(path)
                if os.path.exists(path):
                    raise StorageError("Local partial-write cleanup verification failed.")
            except Exception as exc:
                _record_orphan(
                    "local",
                    user_id,
                    category,
                    os.path.basename(path),
                    "checksum verification failed and cleanup failed",
                )
                raise StorageError("Local write verification failed; cleanup failed and was recorded.") from exc
            raise StorageError("Local write verification failed; partial write cleaned successfully.")
        return os.path.basename(path)

    def read_file(self, user_id: int, category: str, filename: str) -> bytes:
        path = self._file_path(user_id, category, filename)
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        with open(path, "rb") as handle:
            return handle.read()

    def exists(self, user_id: int, category: str, filename: str) -> bool:
        path = self._file_path(user_id, category, filename)
        return os.path.exists(path)

    def delete_file(self, user_id: int, category: str, filename: str) -> bool:
        path = self._file_path(user_id, category, filename)
        if os.path.exists(path):
            os.remove(path)
            if os.path.exists(path):
                raise StorageError("Local file deletion verification failed.")
            return True
        return False

    def delete_user_files(self, user_id: int, category: str) -> None:
        user_dir = self._user_dir(user_id, category)
        if os.path.exists(user_dir):
            shutil.rmtree(user_dir)
        if os.path.exists(user_dir):
            raise StorageError("Local user cleanup verification failed.")

    def verify_file(
        self,
        user_id: int,
        category: str,
        filename: str,
        expected_sha256: str,
    ) -> bool:
        try:
            data = self.read_file(user_id, category, filename)
        except FileNotFoundError:
            return False
        return hashlib.sha256(data).hexdigest() == expected_sha256.lower()


class GCSStorageBackend:
    """Google Cloud Storage backend (private objects only, lazy-imported)."""

    def __init__(self, bucket_name: str, client: Optional[object] = None) -> None:
        if not bucket_name:
            raise StorageError("GCS_BUCKET_NAME is required when STORAGE_BACKEND=gcs.")
        self.bucket_name = bucket_name
        if client is not None:
            self._client = client
        else:
            from google.cloud import storage

            self._client = storage.Client()
        self._bucket = self._client.bucket(self.bucket_name)

    def _object_key(self, user_id: int, category: str, filename: str) -> str:
        _validate_category(category)
        safe_name = _sanitize_filename(filename)
        return f"users/{int(user_id)}/{category}/{safe_name}"

    def save_file(
        self,
        user_id: int,
        category: str,
        filename: str,
        data: bytes,
        overwrite: bool = False,
    ) -> str:
        key = self._object_key(user_id, category, filename)
        try:
            blob = self._bucket.blob(key)
            existed_before = blob.exists()
            previous_data = None
            if existed_before:
                try:
                    previous_data = blob.download_as_bytes()
                except Exception as exc:
                    raise StorageError("Unable to preserve existing GCS object before write.") from exc
            if overwrite:
                blob.upload_from_string(data, content_type=self._content_type(filename))
            else:
                if blob.exists():
                    raise StorageError("A file already exists at the requested GCS key.")
                try:
                    blob.upload_from_string(
                        data,
                        content_type=self._content_type(filename),
                        if_generation_match=0,
                    )
                except TypeError:
                    if blob.exists():
                        raise StorageError("A file already exists at the requested GCS key.")
                    blob.upload_from_string(data, content_type=self._content_type(filename))
            # GCS objects are private unless IAM/policy or an ACL explicitly grants access.
            # This implementation never calls make_public or sets a public ACL.
        except Exception as exc:
            if isinstance(exc, StorageError):
                raise
            raise StorageError("Unable to store file in GCS.") from exc
        if not self.verify_file(user_id, category, filename, hashlib.sha256(data).hexdigest()):
            if existed_before:
                if previous_data is None:
                    _record_orphan(
                        "gcs", user_id, category, filename,
                        "overwrite checksum mismatch and previous data unavailable",
                    )
                    raise StorageError("GCS overwrite verification failed and could not be restored.")
                try:
                    blob.upload_from_string(previous_data, content_type=self._content_type(filename))
                    previous_sha = hashlib.sha256(previous_data).hexdigest()
                    if not self.verify_file(user_id, category, filename, previous_sha):
                        raise StorageError("Restored GCS object verification failed.")
                except Exception as exc:
                    _record_orphan(
                        "gcs", user_id, category, filename,
                        "overwrite checksum mismatch and rollback failed",
                    )
                    raise StorageError("GCS overwrite verification failed and rollback was recorded.") from exc
                raise StorageError("GCS overwrite write verification failed; previous object restored.")
            try:
                if blob.exists():
                    blob.delete()
                if blob.exists():
                    raise StorageError("GCS partial-write cleanup verification failed.")
            except Exception as exc:
                _record_orphan(
                    "gcs",
                    user_id,
                    category,
                    filename,
                    "checksum verification failed and cleanup failed",
                )
                raise StorageError("GCS write verification failed; cleanup failed and was recorded.") from exc
            raise StorageError("GCS write verification failed; partial write cleaned successfully.")
        return _sanitize_filename(filename)

    @staticmethod
    def _content_type(filename: str) -> str:
        return "application/pdf" if filename.lower().endswith(".pdf") else "application/octet-stream"

    def read_file(self, user_id: int, category: str, filename: str) -> bytes:
        key = self._object_key(user_id, category, filename)
        try:
            blob = self._bucket.blob(key)
            if not blob.exists():
                raise FileNotFoundError(key)
            return blob.download_as_bytes()
        except FileNotFoundError:
            raise
        except Exception as exc:
            raise StorageError("Unable to read file from GCS.") from exc

    def exists(self, user_id: int, category: str, filename: str) -> bool:
        key = self._object_key(user_id, category, filename)
        try:
            return bool(self._bucket.blob(key).exists())
        except Exception as exc:
            raise StorageError("Unable to check file in GCS.") from exc

    def delete_file(self, user_id: int, category: str, filename: str) -> bool:
        key = self._object_key(user_id, category, filename)
        try:
            blob = self._bucket.blob(key)
            if blob.exists():
                blob.delete()
                if blob.exists():
                    raise StorageError("GCS file deletion verification failed.")
                return True
            return False
        except Exception as exc:
            raise StorageError("Unable to delete file from GCS.") from exc

    def delete_user_files(self, user_id: int, category: str) -> None:
        _validate_category(category)
        prefix = f"users/{int(user_id)}/{category}/"
        try:
            for blob in self._client.list_blobs(self.bucket_name, prefix=prefix):
                blob.delete()
        except Exception as exc:
            raise StorageError("Unable to delete user files from GCS.") from exc
        try:
            remaining = list(self._client.list_blobs(self.bucket_name, prefix=prefix))
        except Exception as exc:
            raise StorageError("Unable to verify GCS user cleanup.") from exc
        if remaining:
            raise StorageError(
                f"GCS user cleanup verification failed with {len(remaining)} remaining object(s)."
            )

    def verify_file(
        self,
        user_id: int,
        category: str,
        filename: str,
        expected_sha256: str,
    ) -> bool:
        try:
            data = self.read_file(user_id, category, filename)
        except FileNotFoundError:
            return False
        return hashlib.sha256(data).hexdigest() == expected_sha256.lower()


class SupabaseStorageBackend:
    """Supabase Storage backend (private bucket only, lazy-imported)."""

    def __init__(
        self,
        supabase_url: str,
        service_role_key: str,
        bucket_name: str,
        client: Optional[object] = None,
    ) -> None:
        if not supabase_url:
            raise StorageError("SUPABASE_URL is required when STORAGE_BACKEND=supabase.")
        if not service_role_key:
            raise StorageError("SUPABASE_SERVICE_ROLE_KEY is required when STORAGE_BACKEND=supabase.")
        if not bucket_name:
            raise StorageError("SUPABASE_STORAGE_BUCKET is required when STORAGE_BACKEND=supabase.")
        self.supabase_url = supabase_url
        self.bucket_name = bucket_name
        if client is not None:
            self._client = client
        else:
            from supabase import create_client

            self._client = create_client(supabase_url, service_role_key)
        self._bucket = self._client.storage.from_(self.bucket_name)

    def _object_key(self, user_id: int, category: str, filename: str) -> str:
        _validate_category(category)
        safe_name = _sanitize_filename(filename)
        return f"users/{int(user_id)}/{category}/{safe_name}"

    @staticmethod
    def _content_type(filename: str) -> str:
        return "application/pdf" if filename.lower().endswith(".pdf") else "application/octet-stream"

    def _list_objects(self, prefix: str) -> list[dict]:
        items = self._bucket.list(prefix)
        return list(items or [])

    def exists(self, user_id: int, category: str, filename: str) -> bool:
        _validate_category(category)
        safe_name = _sanitize_filename(filename)
        prefix = f"users/{int(user_id)}/{category}"
        try:
            items = self._list_objects(prefix)
            return any(isinstance(item, dict) and item.get("name") == safe_name for item in items)
        except Exception as exc:
            raise StorageError("Unable to check file in Supabase Storage.") from exc

    def read_file(self, user_id: int, category: str, filename: str) -> bytes:
        key = self._object_key(user_id, category, filename)
        try:
            if not self.exists(user_id, category, filename):
                raise FileNotFoundError(key)
            data = self._bucket.download(key)
            if not isinstance(data, (bytes, bytearray)):
                raise StorageError("Invalid response from Supabase Storage download.")
            return bytes(data)
        except FileNotFoundError:
            raise
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError("Unable to read file from Supabase Storage.") from exc

    def save_file(
        self,
        user_id: int,
        category: str,
        filename: str,
        data: bytes,
        overwrite: bool = False,
    ) -> str:
        key = self._object_key(user_id, category, filename)
        try:
            existed_before = self.exists(user_id, category, filename)
            previous_data = None
            if existed_before:
                if not overwrite:
                    raise StorageError("A file already exists at the requested Supabase Storage key.")
                try:
                    previous_data = self.read_file(user_id, category, filename)
                except Exception as exc:
                    raise StorageError("Unable to preserve existing Supabase Storage object before write.") from exc
                self._bucket.update(
                    key,
                    data,
                    {"content-type": self._content_type(filename), "upsert": "true"},
                )
            else:
                self._bucket.upload(
                    key,
                    data,
                    {"content-type": self._content_type(filename), "upsert": "false"},
                )
        except Exception as exc:
            if isinstance(exc, StorageError):
                raise
            raise StorageError("Unable to store file in Supabase Storage.") from exc

        if not self.verify_file(user_id, category, filename, hashlib.sha256(data).hexdigest()):
            if existed_before:
                if previous_data is None:
                    _record_orphan(
                        "supabase", user_id, category, filename,
                        "overwrite checksum mismatch and previous data unavailable",
                    )
                    raise StorageError("Supabase overwrite verification failed and could not be restored.")
                try:
                    self._bucket.update(
                        key,
                        previous_data,
                        {"content-type": self._content_type(filename), "upsert": "true"},
                    )
                    previous_sha = hashlib.sha256(previous_data).hexdigest()
                    if not self.verify_file(user_id, category, filename, previous_sha):
                        raise StorageError("Restored Supabase Storage object verification failed.")
                except Exception as exc:
                    _record_orphan(
                        "supabase", user_id, category, filename,
                        "overwrite checksum mismatch and rollback failed",
                    )
                    raise StorageError("Supabase overwrite verification failed and rollback was recorded.") from exc
                raise StorageError("Supabase overwrite write verification failed; previous object restored.")
            try:
                if self.exists(user_id, category, filename):
                    self._bucket.remove([key])
                if self.exists(user_id, category, filename):
                    raise StorageError("Supabase partial-write cleanup verification failed.")
            except Exception as exc:
                _record_orphan(
                    "supabase",
                    user_id,
                    category,
                    filename,
                    "checksum verification failed and cleanup failed",
                )
                raise StorageError("Supabase write verification failed; cleanup failed and was recorded.") from exc
            raise StorageError("Supabase write verification failed; partial write cleaned successfully.")
        return _sanitize_filename(filename)

    def delete_file(self, user_id: int, category: str, filename: str) -> bool:
        key = self._object_key(user_id, category, filename)
        try:
            if self.exists(user_id, category, filename):
                self._bucket.remove([key])
                if self.exists(user_id, category, filename):
                    raise StorageError("Supabase file deletion verification failed.")
                return True
            return False
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError("Unable to delete file from Supabase Storage.") from exc

    def delete_user_files(self, user_id: int, category: str) -> None:
        _validate_category(category)
        prefix = f"users/{int(user_id)}/{category}"
        try:
            items = self._list_objects(prefix)
            keys = [
                f"{prefix}/{item['name']}"
                for item in items
                if isinstance(item, dict) and item.get("name")
            ]
            if keys:
                self._bucket.remove(keys)
        except Exception as exc:
            raise StorageError("Unable to delete user files from Supabase Storage.") from exc
        try:
            remaining = [
                item for item in self._list_objects(prefix)
                if isinstance(item, dict) and item.get("name")
            ]
        except Exception as exc:
            raise StorageError("Unable to verify Supabase Storage user cleanup.") from exc
        if remaining:
            raise StorageError(
                f"Supabase Storage user cleanup verification failed with {len(remaining)} remaining object(s)."
            )

    def verify_file(
        self,
        user_id: int,
        category: str,
        filename: str,
        expected_sha256: str,
    ) -> bool:
        try:
            data = self.read_file(user_id, category, filename)
        except FileNotFoundError:
            return False
        return hashlib.sha256(data).hexdigest() == expected_sha256.lower()


def get_storage_backend(uploads_dir: str, passports_dir: str):
    backend = os.getenv("STORAGE_BACKEND", "local").strip().lower() or "local"
    if backend == "gcs":
        bucket_name = os.getenv("GCS_BUCKET_NAME", "").strip()
        return GCSStorageBackend(bucket_name=bucket_name)
    if backend == "supabase":
        return SupabaseStorageBackend(
            supabase_url=os.getenv("SUPABASE_URL", "").strip(),
            service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip(),
            bucket_name=os.getenv("SUPABASE_STORAGE_BUCKET", "").strip(),
        )
    return LocalStorageBackend(uploads_dir=uploads_dir, passports_dir=passports_dir)
