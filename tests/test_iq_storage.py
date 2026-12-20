
import hashlib
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from app.iq_storage import IQStorage, IQStorageError


class TestIQStorage(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.storage = IQStorage(
            base_dir=self.temp_dir.name,
            max_storage_bytes=100,
            min_free_bytes=10,
            chunk_size=4,
        )

        self.metadata = {
            "norad_id": 25544,
            "satellite_name": "ISS",
            "center_frequency_hz": 145800000.0,
            "sample_rate_hz": 1024000,
            "sample_format": "test_iq",
            "device_name": "Test SDR",
        }

    def mock_disk_usage(self, free=1000):
        return SimpleNamespace(
            total=2000,
            used=2000 - free,
            free=free,
        )

    def test_storage_inventory_is_scanned_once_per_recording(self):
        with patch.object(
            self.storage, "_completed_storage_bytes", wraps=self.storage._completed_storage_bytes,
        ) as inventory:
            recording = self.storage.write_recording(iter([b"abcd", b"efgh"]), self.metadata)
        inventory.assert_called_once_with()
        self.assertEqual(self.storage.read_recording(recording["iq_file_path"])["file_size_bytes"], 8)

    @patch("app.iq_storage.shutil.disk_usage")
    def test_write_recording_rejects_empty_iq(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        with self.assertRaisesRegex(
            IQStorageError,
            "IQ recording contains no samples",
        ):
            self.storage.write_recording(
                b"",
                self.metadata,
                recording_id="empty001",
            )

    @patch("app.iq_storage.shutil.disk_usage")
    def test_write_recording(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        data = bytes(range(20))

        result = self.storage.write_recording(
            data,
            self.metadata,
            recording_id="test001",
        )

        iq_path = Path(result["iq_file_path"])
        metadata_path = Path(result["metadata_file_path"])

        self.assertTrue(iq_path.is_file())
        self.assertTrue(metadata_path.is_file())
        self.assertEqual(iq_path.read_bytes(), data)
        self.assertEqual(result["file_size_bytes"], len(data))

        self.assertEqual(
            result["sha256"],
            hashlib.sha256(data).hexdigest(),
        )

        self.assertEqual(
            result["metadata"]["norad_id"],
            25544,
        )

    @patch("app.iq_storage.shutil.disk_usage")
    def test_chunked_recording(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        chunks = [
            b"abcd",
            b"efgh",
            b"ijkl",
        ]

        result = self.storage.write_recording(
            iter(chunks),
            self.metadata,
            recording_id="chunks001",
        )

        expected = b"".join(chunks)

        self.assertEqual(
            Path(result["iq_file_path"]).read_bytes(),
            expected,
        )

        self.assertEqual(
            result["file_size_bytes"],
            len(expected),
        )

    @patch("app.iq_storage.shutil.disk_usage")
    def test_active_recording_is_not_double_counted(
        self,
        disk_usage,
    ):
        disk_usage.return_value = self.mock_disk_usage()

        chunks = [
            b"a" * 40,
            b"b" * 40,
        ]

        result = self.storage.write_recording(
            iter(chunks),
            self.metadata,
            recording_id="doublecount001",
        )

        iq_path = Path(result["iq_file_path"])

        self.assertTrue(iq_path.is_file())
        self.assertEqual(iq_path.stat().st_size, 80)
        self.assertEqual(result["file_size_bytes"], 80)

    @patch("app.iq_storage.shutil.disk_usage")
    def test_cumulative_recording_budget(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        chunks = [
            b"a" * 40,
            b"b" * 40,
            b"c" * 40,
        ]

        with self.assertRaises(IQStorageError):
            self.storage.write_recording(
                iter(chunks),
                self.metadata,
                recording_id="overbudget001",
            )

        partial_files = list(
            Path(self.temp_dir.name).rglob("*.iq.partial")
        )

        self.assertTrue(partial_files)
        self.assertEqual(partial_files[0].stat().st_size, 80)

    @patch("app.iq_storage.shutil.disk_usage")
    def test_minimum_free_space(self, disk_usage):
        disk_usage.side_effect = [
            self.mock_disk_usage(free=15),
            self.mock_disk_usage(free=15),
            self.mock_disk_usage(free=11),
        ]

        with self.assertRaises(IQStorageError):
            self.storage.write_recording(
                b"123456",
                self.metadata,
                recording_id="lowspace001",
            )

    @patch("app.iq_storage.shutil.disk_usage")
    def test_invalid_metadata(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        invalid_metadata = dict(self.metadata)
        invalid_metadata.pop("sample_rate_hz")

        with self.assertRaises(ValueError):
            self.storage.write_recording(
                b"1234",
                invalid_metadata,
                recording_id="invalid001",
            )

    @patch("app.iq_storage.shutil.disk_usage")
    def test_invalid_chunk_type(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        chunks = [
            b"valid",
            "invalid",
        ]

        with self.assertRaises(TypeError):
            self.storage.write_recording(
                iter(chunks),
                self.metadata,
                recording_id="badchunk001",
            )

        partial_files = list(
            Path(self.temp_dir.name).rglob("*.iq.partial")
        )

        self.assertTrue(partial_files)
        self.assertEqual(
            partial_files[0].read_bytes(),
            b"valid",
        )

    @patch("app.iq_storage.shutil.disk_usage")
    def test_duplicate_recording_id(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        self.storage.write_recording(
            b"first",
            self.metadata,
            recording_id="duplicate001",
        )

        with self.assertRaises(IQStorageError):
            self.storage.write_recording(
                b"second",
                self.metadata,
                recording_id="duplicate001",
            )

    @patch("app.iq_storage.shutil.disk_usage")
    def test_partial_files_count_towards_budget(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        partial = (
            Path(self.temp_dir.name)
            / "existing.iq.partial"
        )
        partial.write_bytes(b"x" * 95)

        with self.assertRaises(IQStorageError):
            self.storage.write_recording(
                b"123456",
                self.metadata,
                recording_id="partialbudget001",
            )

    @patch("app.iq_storage.shutil.disk_usage")
    def test_storage_status(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        directory = Path(self.temp_dir.name)
        (directory / "completed.iq").write_bytes(b"a" * 10)
        (directory / "unfinished.iq.partial").write_bytes(b"b" * 5)

        status = self.storage.get_storage_status()

        self.assertEqual(status["recordings_bytes"], 15)
        self.assertEqual(status["max_storage_bytes"], 100)
        self.assertEqual(status["min_free_bytes"], 10)

    @patch("app.iq_storage.shutil.disk_usage")
    def test_write_oserror_preserves_partial_file(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        def failing_chunks():
            yield b"valid-data"
            raise OSError("No space left on device")

        with self.assertRaises(OSError):
            self.storage.write_recording(
                failing_chunks(),
                self.metadata,
                recording_id="diskerror001",
            )

        partial_files = list(
            Path(self.temp_dir.name).rglob("*.iq.partial")
        )
        self.assertEqual(len(partial_files), 1)
        self.assertEqual(
            partial_files[0].read_bytes(),
            b"valid-data",
        )

    @patch("app.iq_storage.os.replace")
    @patch("app.iq_storage.shutil.disk_usage")
    def test_metadata_rename_failure_preserves_partial_iq(
        self,
        disk_usage,
        mocked_replace,
    ):
        disk_usage.return_value = self.mock_disk_usage()

        def replace_side_effect(source, destination):
            if str(destination).endswith(".json"):
                raise OSError("Metadata rename failed")

            return Path(source).rename(destination)

        mocked_replace.side_effect = replace_side_effect

        with self.assertRaises(OSError):
            self.storage.write_recording(
                b"test-data",
                self.metadata,
                recording_id="metadataerror001",
            )

        final_iq_files = list(
            Path(self.temp_dir.name).rglob("*.iq")
        )
        self.assertFalse(final_iq_files)

        root = Path(self.temp_dir.name)

        partial_files = list(
            root.rglob("capture_metadataerror001.iq.partial")
        )

        self.assertEqual(len(partial_files), 1)
        self.assertEqual(
            partial_files[0].read_bytes(),
            b"test-data",
        )

        manifests = list(
            root.rglob("capture_metadataerror001.recovery.json")
        )

        self.assertEqual(len(manifests), 1)

        from app.iq_recovery_manifest import read_manifest

        manifest = read_manifest(manifests[0])

        self.assertEqual(
            manifest["recording_id"],
            "metadataerror001",
        )

        self.assertFalse(manifest["iq_verified"])

        partial_metadata = list(
            root.rglob("capture_metadataerror001.json.partial")
        )

        self.assertEqual(len(partial_metadata), 1)

        import json
        import hashlib

        metadata = json.loads(
            partial_metadata[0].read_text()
        )

        self.assertEqual(
            metadata["sha256"],
            hashlib.sha256(b"test-data").hexdigest(),
        )

        self.assertEqual(
            metadata["file_size_bytes"],
            len(b"test-data"),
        )



    @patch("app.iq_storage.os.rename")
    @patch("app.iq_storage.os.replace")
    @patch("app.iq_storage.shutil.disk_usage")
    def test_metadata_and_rollback_failure_preserves_iq(
        self, disk_usage, mocked_replace, mocked_rename
    ):
        import os
        import hashlib
        import json

        disk_usage.return_value = self.mock_disk_usage()

        def replace_side_effect(source, destination):
            if str(destination).endswith(".json"):
                raise OSError("Original metadata failure")

            # Publish the IQ without using the mocked rename.
            os.link(source, destination)
            os.unlink(source)

        mocked_replace.side_effect = replace_side_effect
        mocked_rename.side_effect = OSError("Secondary rollback failure")

        with self.assertRaisesRegex(
            OSError, "Original metadata failure"
        ):
            self.storage.write_recording(
                b"test-data",
                self.metadata,
                recording_id="doublefailure001",
            )

        root = Path(self.temp_dir.name)

        files = list(
            root.rglob("capture_doublefailure001.iq")
        )

        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes(), b"test-data")

        manifests = list(
            root.rglob("capture_doublefailure001.recovery.json")
        )

        self.assertEqual(len(manifests), 1)

        metadata_files = list(
            root.rglob("capture_doublefailure001.json.partial")
        )

        self.assertEqual(len(metadata_files), 1)

        metadata = json.loads(metadata_files[0].read_text())

        self.assertEqual(
            metadata["sha256"],
            hashlib.sha256(b"test-data").hexdigest(),
        )

        mocked_rename.assert_called_once()

    @patch("app.iq_storage.shutil.disk_usage")
    def test_read_recording_metadata(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()
        data = bytes(range(20))

        written = self.storage.write_recording(
            data,
            self.metadata,
            recording_id="read001",
        )

        result = self.storage.read_recording(
            written["iq_file_path"]
        )

        self.assertEqual(result["file_size_bytes"], 20)
        self.assertEqual(result["sha256"], written["sha256"])
        self.assertEqual(
            result["metadata"]["satellite_name"],
            "ISS",
        )

    @patch("app.iq_storage.shutil.disk_usage")
    def test_read_recording_in_chunks(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()
        data = bytes(range(20))

        written = self.storage.write_recording(
            data,
            self.metadata,
            recording_id="readchunks001",
        )

        chunks = list(
            self.storage.read_recording_chunks(
                written["iq_file_path"]
            )
        )

        self.assertEqual(b"".join(chunks), data)
        self.assertTrue(all(len(chunk) <= 4 for chunk in chunks))

    @patch("app.iq_storage.shutil.disk_usage")
    def test_read_recording_custom_chunk_size(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()
        data = bytes(range(20))

        written = self.storage.write_recording(
            data,
            self.metadata,
            recording_id="customchunks001",
        )

        chunks = list(
            self.storage.read_recording_chunks(
                written["iq_file_path"],
                chunk_size=7,
            )
        )

        self.assertEqual(b"".join(chunks), data)
        self.assertEqual(
            [len(chunk) for chunk in chunks],
            [7, 7, 6],
        )

    def test_read_missing_recording(self):
        missing_path = (
            Path(self.temp_dir.name) / "missing.iq"
        )

        with self.assertRaises(IQStorageError):
            self.storage.read_recording(missing_path)

    @patch("app.iq_storage.shutil.disk_usage")
    def test_read_recording_rejects_empty_iq(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        written = self.storage.write_recording(
            b"valid-iq-data",
            self.metadata,
            recording_id="emptyread001",
        )

        iq_path = Path(written["iq_file_path"])
        iq_path.write_bytes(b"")

        with self.assertRaisesRegex(
            IQStorageError,
            "IQ recording contains no samples",
        ):
            self.storage.read_recording(iq_path)

    @patch("app.iq_storage.shutil.disk_usage")
    def test_read_recording_size_mismatch(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        written = self.storage.write_recording(
            b"original-data",
            self.metadata,
            recording_id="sizemismatch001",
        )

        iq_path = Path(written["iq_file_path"])
        iq_path.write_bytes(b"modified-data-with-different-size")

        with self.assertRaises(IQStorageError):
            self.storage.read_recording(iq_path)

    @patch("app.iq_storage.shutil.disk_usage")
    def test_read_recording_checksum_mismatch(self, disk_usage):
        disk_usage.return_value = self.mock_disk_usage()

        data = b"original-data"

        written = self.storage.write_recording(
            data,
            self.metadata,
            recording_id="checksummismatch001",
        )

        iq_path = Path(written["iq_file_path"])

        # Change the content without changing the file size.
        iq_path.write_bytes(b"modified-data")

        self.assertEqual(iq_path.stat().st_size, len(data))

        with self.assertRaisesRegex(
            IQStorageError,
            "SHA-256 checksum does not match",
        ):
            self.storage.read_recording(iq_path)

if __name__ == "__main__":
    unittest.main()
