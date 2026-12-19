import hashlib
import json
import os
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from app.iq_storage import IQStorage, IQStorageError


class IQChecksumCacheTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name).resolve()

        self.storage = IQStorage(
            base_dir=self.root,
            min_free_bytes=0,
        )

        self.path = self.root / "capture_cache_test.iq"
        self.data = bytes(range(256)) * 4096

        self.path.write_bytes(self.data)

        self.sidecar = self.path.with_suffix(".json")

        self.metadata = {
            "file_path": str(self.path),
            "file_size_bytes": len(self.data),
            "sample_format": "ci8_interleaved",
            "sha256": hashlib.sha256(self.data).hexdigest(),
        }

        self.sidecar.write_text(json.dumps(self.metadata))

    def test_unchanged_file_uses_cache(self):
        with patch(
            "app.iq_storage.hashlib.sha256",
            wraps=hashlib.sha256,
        ) as sha256:
            self.storage.read_recording(self.path)
            self.storage.read_recording(self.path)

            self.assertEqual(sha256.call_count, 1)

    def test_chunk_reader_reuses_verification(self):
        self.storage.read_recording(self.path)

        with patch(
            "app.iq_storage.hashlib.sha256",
            wraps=hashlib.sha256,
        ) as sha256:
            data = b"".join(
                self.storage.read_recording_chunks(self.path)
            )

            self.assertEqual(data, self.data)
            self.assertEqual(sha256.call_count, 0)

    def test_same_size_corruption_detected(self):
        self.storage.read_recording(self.path)

        before = self.path.stat()

        with self.path.open("r+b") as output:
            output.write(b"\xff\xff")

        os.utime(
            self.path,
            ns=(before.st_atime_ns, before.st_mtime_ns),
        )

        with self.assertRaises(IQStorageError):
            self.storage.read_recording(self.path)

    def test_changed_expected_checksum_detected(self):
        self.storage.read_recording(self.path)

        self.metadata["sha256"] = "0" * 64
        self.sidecar.write_text(json.dumps(self.metadata))

        with self.assertRaises(IQStorageError):
            self.storage.read_recording(self.path)

    def test_deleted_recording_detected(self):
        self.storage.read_recording(self.path)
        self.path.unlink()

        with self.assertRaises(IQStorageError):
            self.storage.read_recording(self.path)

    def test_deleted_sidecar_detected(self):
        self.storage.read_recording(self.path)
        self.sidecar.unlink()

        with self.assertRaises(IQStorageError):
            self.storage.read_recording(self.path)

    def test_cache_size_is_bounded(self):
        self.storage._checksum_cache_limit = 2

        for index in range(3):
            path = self.root / f"capture_{index}.iq"
            path.write_bytes(self.data)

            metadata = dict(
                self.metadata,
                file_path=str(path),
            )

            path.with_suffix(".json").write_text(
                json.dumps(metadata)
            )

            self.storage.read_recording(path)

        self.assertEqual(
            len(self.storage._checksum_cache), 2
        )


if __name__ == "__main__":
    unittest.main()
