import os
import hashlib
import tempfile
import unittest
from unittest.mock import Mock, patch

from services.storage_service import (
    GCSStorageBackend,
    LocalStorageBackend,
    StorageError,
    get_storage_backend,
)


class LocalStorageServiceTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.uploads = os.path.join(self.tempdir.name, "uploads")
        self.passports = os.path.join(self.tempdir.name, "passports")
        self.storage = LocalStorageBackend(self.uploads, self.passports)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_save_read_exists_delete_and_category_layout(self):
        self.assertEqual(
            self.storage.save_file(7, "reports", "report.txt", b"report"),
            "report.txt",
        )
        self.assertTrue(os.path.isfile(os.path.join(self.uploads, "user_7", "report.txt")))
        self.assertEqual(self.storage.read_file(7, "reports", "report.txt"), b"report")
        self.assertTrue(self.storage.exists(7, "reports", "report.txt"))
        self.assertTrue(self.storage.delete_file(7, "reports", "report.txt"))
        self.assertFalse(self.storage.exists(7, "reports", "report.txt"))

    def test_user_isolation_and_delete_user_files(self):
        self.storage.save_file(1, "reports", "one.txt", b"one")
        self.storage.save_file(2, "reports", "two.txt", b"two")
        self.storage.save_file(1, "passports", "passport.pdf", b"pdf")
        self.storage.delete_user_files(1, "reports")
        self.assertFalse(self.storage.exists(1, "reports", "one.txt"))
        self.assertTrue(self.storage.exists(2, "reports", "two.txt"))
        self.assertTrue(self.storage.exists(1, "passports", "passport.pdf"))

    def test_missing_invalid_and_traversal_inputs(self):
        with self.assertRaises(FileNotFoundError):
            self.storage.read_file(1, "reports", "missing.txt")
        with self.assertRaises(StorageError):
            self.storage.save_file(1, "unknown", "file.txt", b"x")
        for filename in ("", ".", "..", "../secret.txt", "..\\secret.txt", "sub/file.txt"):
            with self.assertRaises(StorageError):
                self.storage.save_file(1, "reports", filename, b"x")

    def test_local_mode_does_not_import_gcs_library(self):
        with patch.dict(os.environ, {"STORAGE_BACKEND": "local", "GCS_BUCKET_NAME": ""}, clear=False):
            with patch.dict("sys.modules", {"google": None, "google.cloud": None, "google.cloud.storage": None}):
                backend = get_storage_backend("uploads", "passports")
        self.assertIsInstance(backend, LocalStorageBackend)

    def test_existing_file_collision_does_not_overwrite(self):
        self.storage.save_file(3, "reports", "collision.txt", b"original")
        with self.assertRaises(StorageError):
            self.storage.save_file(3, "reports", "collision.txt", b"replacement")
        self.assertEqual(
            self.storage.read_file(3, "reports", "collision.txt"),
            b"original",
        )

    def test_overwrite_checksum_mismatch_restores_existing_local_file(self):
        self.storage.save_file(3, "reports", "restore.txt", b"original")
        real_read = self.storage.read_file

        def mismatched_read(user_id, category, filename):
            data = real_read(user_id, category, filename)
            return b"different" if data == b"replacement" else data

        original_save = self.storage.save_file
        with patch.object(self.storage, "read_file", side_effect=mismatched_read):
            with self.assertRaises(StorageError):
                original_save(3, "reports", "restore.txt", b"replacement", overwrite=True)
        self.assertEqual(
            self.storage.read_file(3, "reports", "restore.txt"),
            b"original",
        )

    def test_checksum_verification_and_mismatch(self):
        self.storage.save_file(3, "reports", "checksum.txt", b"contents")
        checksum = hashlib.sha256(b"contents").hexdigest()
        self.assertTrue(
            self.storage.verify_file(3, "reports", "checksum.txt", checksum)
        )
        self.assertFalse(
            self.storage.verify_file(
                3,
                "reports",
                "checksum.txt",
                hashlib.sha256(b"different").hexdigest(),
            )
        )
    def test_repeated_local_cleanup_is_safe(self):
        self.storage.save_file(4, "reports", "repeat.txt", b"x")
        self.storage.delete_user_files(4, "reports")
        self.storage.delete_user_files(4, "reports")
        self.assertFalse(self.storage.exists(4, "reports", "repeat.txt"))


class MockBlob:
    def __init__(self, key, exists=True):
        self.key = key
        self._exists = exists
        self.data = b""
        self.deleted = False

    def exists(self):
        return self._exists

    def upload_from_string(self, data, content_type=None, if_generation_match=None):
        self.data = data
        self._exists = True
        self.content_type = content_type

    def download_as_bytes(self):
        if not self._exists:
            raise FileNotFoundError(self.key)
        return self.data

    def delete(self):
        self.deleted = True
        self._exists = False


class MockGCSBucket:
    def __init__(self):
        self.blobs = {}

    def blob(self, key):
        if key not in self.blobs:
            self.blobs[key] = MockBlob(key, exists=False)
        return self.blobs[key]


class MockGCSClient:
    def __init__(self):
        self.bucket_name = None
        self.bucket_obj = MockGCSBucket()
        self.listed = []

    def bucket(self, bucket_name):
        self.bucket_name = bucket_name
        return self.bucket_obj

    def list_blobs(self, bucket_name, prefix):
        return [
            blob
            for key, blob in self.bucket_obj.blobs.items()
            if key.startswith(prefix) and blob._exists
        ]


class GCSStorageServiceTests(unittest.TestCase):
    def setUp(self):
        self.client = MockGCSClient()
        self.storage = GCSStorageBackend("private-test-bucket", client=self.client)

    def test_mocked_upload_download_delete_and_user_scope(self):
        self.assertEqual(
            self.storage.save_file(42, "reports", "report.pdf", b"%PDF"),
            "report.pdf",
        )
        key = "users/42/reports/report.pdf"
        self.assertIn(key, self.client.bucket_obj.blobs)
        self.assertEqual(self.storage.read_file(42, "reports", "report.pdf"), b"%PDF")
        self.assertTrue(self.storage.exists(42, "reports", "report.pdf"))
        self.assertTrue(self.storage.delete_file(42, "reports", "report.pdf"))
        self.assertFalse(self.storage.exists(42, "reports", "report.pdf"))

    def test_missing_and_invalid_gcs_objects(self):
        with self.assertRaises(FileNotFoundError):
            self.storage.read_file(1, "reports", "missing.txt")
        with self.assertRaises(StorageError):
            self.storage.save_file(1, "invalid", "x.txt", b"x")
        with self.assertRaises(StorageError):
            self.storage.save_file(1, "reports", "../x.txt", b"x")

    def test_gcs_errors_are_wrapped(self):
        failing = Mock()
        failing.exists.side_effect = RuntimeError("service unavailable")
        failing_bucket = Mock()
        failing_bucket.blob.return_value = failing
        failing_client = Mock()
        failing_client.bucket.return_value = failing_bucket
        backend = GCSStorageBackend("private-test-bucket", client=failing_client)
        with self.assertRaises(StorageError):
            backend.exists(1, "reports", "report.txt")

    def test_delete_user_files_only_deletes_matching_prefix(self):
        self.storage.save_file(1, "reports", "one.txt", b"1")
        self.storage.save_file(2, "reports", "two.txt", b"2")
        self.storage.delete_user_files(1, "reports")
        self.assertFalse(self.storage.exists(1, "reports", "one.txt"))
        self.assertTrue(self.storage.exists(2, "reports", "two.txt"))

    def test_existing_gcs_object_collision_does_not_overwrite(self):
        self.storage.save_file(42, "reports", "collision.txt", b"original")
        with self.assertRaises(StorageError):
            self.storage.save_file(42, "reports", "collision.txt", b"replacement")
        self.assertEqual(
            self.storage.read_file(42, "reports", "collision.txt"),
            b"original",
        )

    def test_gcs_checksum_verification_and_mismatch(self):
        self.storage.save_file(42, "reports", "checksum.txt", b"contents")
        checksum = hashlib.sha256(b"contents").hexdigest()
        self.assertTrue(
            self.storage.verify_file(42, "reports", "checksum.txt", checksum)
        )
        self.assertFalse(
            self.storage.verify_file(
                42,
                "reports",
                "checksum.txt",
                hashlib.sha256(b"different").hexdigest(),
            )
        )

    def test_gcs_checksum_mismatch_cleanup_success(self):
        blob = self.client.bucket_obj.blob("users/42/reports/mismatch.txt")
        blob.upload_from_string = Mock(side_effect=lambda data, content_type=None, if_generation_match=None: setattr(blob, "_exists", True))
        blob.download_as_bytes = Mock(return_value=b"different")
        with self.assertRaises(StorageError):
            self.storage.save_file(42, "reports", "mismatch.txt", b"expected")
        self.assertFalse(self.storage.exists(42, "reports", "mismatch.txt"))

    def test_gcs_overwrite_checksum_mismatch_restores_previous_object(self):
        self.storage.save_file(42, "reports", "restore.txt", b"original")
        blob = self.client.bucket_obj.blobs["users/42/reports/restore.txt"]
        blob.download_as_bytes = Mock(
            side_effect=[b"original", b"different", b"original"]
        )
        with self.assertRaises(StorageError):
            self.storage.save_file(
                42,
                "reports",
                "restore.txt",
                b"replacement",
                overwrite=True,
            )
        self.assertEqual(blob.data, b"original")

    def test_gcs_checksum_mismatch_cleanup_failure_creates_manifest_retry(self):
        import services.storage_service as storage_module

        blob = self.client.bucket_obj.blob("users/42/reports/mismatch-fail.txt")
        blob.upload_from_string = Mock(side_effect=lambda data, content_type=None, if_generation_match=None: setattr(blob, "_exists", True))
        blob.download_as_bytes = Mock(return_value=b"different")
        blob.delete = Mock(side_effect=RuntimeError("delete failed"))
        with tempfile.TemporaryDirectory() as tempdir:
            manifest_path = os.path.join(tempdir, "cleanup", "manifest.json")
            with patch.object(storage_module, "ORPHAN_MANIFEST_PATH", manifest_path):
                with self.assertRaises(StorageError):
                    self.storage.save_file(42, "reports", "mismatch-fail.txt", b"expected")
            from services.orphan_cleanup_service import OrphanCleanupManifest
            manifest = OrphanCleanupManifest(manifest_path)._read()
            self.assertEqual(len(manifest["entries"]), 1)
            self.assertEqual(manifest["entries"][0]["object_key"], "mismatch-fail.txt")

    def test_partial_gcs_cleanup_failure_and_repeat(self):
        self.storage.save_file(5, "reports", "a.txt", b"a")
        self.storage.save_file(5, "reports", "b.txt", b"b")
        failing = self.client.bucket_obj.blobs[
            "users/5/reports/b.txt"
        ]
        failing.delete = Mock(side_effect=RuntimeError("partial failure"))
        with self.assertRaises(StorageError):
            self.storage.delete_user_files(5, "reports")
        failing.delete = Mock()
        failing.delete.side_effect = lambda: setattr(failing, "_exists", False)
        self.storage.delete_user_files(5, "reports")
        self.assertFalse(self.storage.exists(5, "reports", "a.txt"))
        self.assertFalse(self.storage.exists(5, "reports", "b.txt"))


class MigrationReconciliationTests(unittest.TestCase):
    def test_dry_run_detects_missing_local_reference(self):
        from scripts.storage_migration import reconcile

        with tempfile.TemporaryDirectory() as tempdir:
            db_path = os.path.join(tempdir, "migration.db")
            connection = __import__("sqlite3").connect(db_path)
            connection.executescript(
                """
                CREATE TABLE medical_reports (
                    user_id INTEGER,
                    stored_filename TEXT
                );
                CREATE TABLE doctor_passports (
                    user_id INTEGER,
                    pdf_filename TEXT
                );
                INSERT INTO medical_reports VALUES (9, 'missing.txt');
                """
            )
            connection.commit()
            connection.close()
            result = reconcile(
                db_path,
                os.path.join(tempdir, "uploads"),
                os.path.join(tempdir, "passports"),
                False,
            )
            self.assertEqual(result, 1)

    def test_dry_run_detects_local_orphan_without_deleting_it(self):
        from scripts.storage_migration import reconcile

        with tempfile.TemporaryDirectory() as tempdir:
            db_path = os.path.join(tempdir, "migration.db")
            connection = __import__("sqlite3").connect(db_path)
            connection.executescript(
                "CREATE TABLE medical_reports (user_id INTEGER, stored_filename TEXT);"
                "CREATE TABLE doctor_passports (user_id INTEGER, pdf_filename TEXT);"
            )
            connection.commit()
            connection.close()
            uploads = os.path.join(tempdir, "uploads")
            os.makedirs(os.path.join(uploads, "user_1"), exist_ok=True)
            orphan_path = os.path.join(uploads, "user_1", "orphan.txt")
            with open(orphan_path, "wb") as handle:
                handle.write(b"synthetic")
            result = reconcile(db_path, uploads, os.path.join(tempdir, "passports"), False)
            self.assertEqual(result, 0)
            self.assertTrue(os.path.exists(orphan_path))

    def test_destructive_confirmation_is_required(self):
        from scripts.storage_migration import reconcile

        with tempfile.TemporaryDirectory() as tempdir:
            db_path = os.path.join(tempdir, "migration.db")
            connection = __import__("sqlite3").connect(db_path)
            connection.executescript(
                "CREATE TABLE medical_reports (user_id INTEGER, stored_filename TEXT);"
                "CREATE TABLE doctor_passports (user_id INTEGER, pdf_filename TEXT);"
            )
            connection.commit()
            connection.close()
            uploads = os.path.join(tempdir, "uploads")
            os.makedirs(os.path.join(uploads, "user_1"), exist_ok=True)
            orphan_path = os.path.join(uploads, "user_1", "orphan.txt")
            with open(orphan_path, "wb") as handle:
                handle.write(b"synthetic")
            reconcile(
                db_path,
                uploads,
                os.path.join(tempdir, "passports"),
                True,
                "WRONG_CONFIRMATION",
            )
            self.assertTrue(os.path.exists(orphan_path))
            reconcile(
                db_path,
                uploads,
                os.path.join(tempdir, "passports"),
                True,
                "DELETE_UNREFERENCED_OBJECTS",
            )
            self.assertFalse(os.path.exists(orphan_path))


class OrphanCleanupManifestTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tempdir.name, "cleanup", "manifest.json")
        from services.orphan_cleanup_service import OrphanCleanupManifest
        self.manifest = OrphanCleanupManifest(self.path)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_duplicate_prevention_and_invalid_entry(self):
        self.assertTrue(
            self.manifest.record("local", 1, "reports", "orphan.txt", "test")
        )
        self.assertFalse(
            self.manifest.record("local", 1, "reports", "orphan.txt", "again")
        )
        data = self.manifest._read()
        self.assertEqual(len(data["entries"]), 1)
        self.assertFalse(
            self.manifest.validate_entry(
                {"backend": "local", "user_id": 1, "category": "reports",
                 "object_key": "../other.txt", "status": "pending"}
            )
        )

    def test_successful_retry_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tempdir:
            uploads = os.path.join(tempdir, "uploads")
            passports = os.path.join(tempdir, "passports")
            storage = LocalStorageBackend(uploads, passports)
            storage.save_file(1, "reports", "orphan.txt", b"x")
            self.manifest.record("local", 1, "reports", "orphan.txt", "test")
            result = self.manifest.retry(storage)
            self.assertEqual(result["recovered"], 1)
            data = self.manifest._read()
            self.assertEqual(data["entries"][0]["status"], "resolved")
            result = self.manifest.retry(storage)
            self.assertEqual(result["recovered"], 0)

    def test_retry_protects_currently_referenced_passport(self):
        with tempfile.TemporaryDirectory() as tempdir:
            uploads = os.path.join(tempdir, "uploads")
            passports = os.path.join(tempdir, "passports")
            storage = LocalStorageBackend(uploads, passports)
            storage.save_file(1, "passports", "current.pdf", b"pdf")
            self.manifest.record("local", 1, "passports", "current.pdf", "old cleanup")
            result = self.manifest.retry(
                storage,
                protected_keys={(1, "passports", "current.pdf")},
            )
            self.assertEqual(result["remaining"], 0)
            self.assertTrue(storage.exists(1, "passports", "current.pdf"))

    def test_cross_user_retry_is_rejected_by_scope(self):
        with tempfile.TemporaryDirectory() as tempdir:
            uploads = os.path.join(tempdir, "uploads")
            passports = os.path.join(tempdir, "passports")
            storage = LocalStorageBackend(uploads, passports)
            storage.save_file(2, "reports", "other.txt", b"other")
            self.manifest.record("local", 2, "reports", "other.txt", "test")
            result = self.manifest.retry(storage, user_id=1)
            self.assertEqual(result["recovered"], 0)
            self.assertTrue(storage.exists(2, "reports", "other.txt"))


if __name__ == "__main__":
    unittest.main()
