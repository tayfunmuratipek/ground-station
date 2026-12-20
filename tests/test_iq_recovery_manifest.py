import tempfile
import unittest

from datetime import datetime, timezone
from pathlib import Path

from app.iq_recovery_manifest import (
    write_manifest,
    read_manifest,
)


class IQRecoveryManifestTests(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

        self.path = (
            Path(self.directory.name)
            / "capture_test.recovery.json"
        )

        self.started_at = datetime.now(timezone.utc)

        self.metadata = {
            "norad_id": 57166,
            "sample_rate_hz": 2000000,
            "center_frequency_hz": 137900000,
            "sample_format": "ci8_interleaved",
        }

    def write(self):
        return write_manifest(
            self.path,
            "test-recording",
            self.metadata,
            self.started_at,
        )

    def test_manifest_roundtrip(self):
        expected = self.write()
        self.assertEqual(read_manifest(self.path), expected)

    def test_recording_identity(self):
        self.write()
        result = read_manifest(self.path)

        self.assertEqual(
            result["recording_id"],
            "test-recording",
        )

    def test_original_metadata_preserved(self):
        self.write()

        self.assertEqual(
            read_manifest(self.path)["metadata"],
            self.metadata,
        )

    def test_original_start_time_preserved(self):
        self.write()

        self.assertEqual(
            read_manifest(self.path)["started_at"],
            self.started_at.isoformat(),
        )

    def test_not_verified_automatically(self):
        self.write()

        self.assertFalse(
            read_manifest(self.path)["iq_verified"]
        )

    def test_existing_manifest_not_overwritten(self):
        self.write()
        original = self.path.read_bytes()

        with self.assertRaises(FileExistsError):
            write_manifest(
                self.path,
                "different-recording",
                self.metadata,
                self.started_at,
            )

        self.assertEqual(
            self.path.read_bytes(),
            original,
        )

    def test_missing_identity_rejected(self):
        with self.assertRaises(ValueError):
            write_manifest(
                self.path,
                "",
                self.metadata,
                self.started_at,
            )

        self.assertFalse(self.path.exists())

    def test_naive_timestamp_rejected(self):
        with self.assertRaises(ValueError):
            write_manifest(
                self.path,
                "test",
                self.metadata,
                datetime.now(),
            )

    def test_invalid_schema_rejected(self):
        self.path.write_text(
            '{"schema_version":999}'
        )

        with self.assertRaises(ValueError):
            read_manifest(self.path)

    def test_no_temporary_file_after_success(self):
        self.write()

        self.assertFalse(
            self.path.with_name(
                self.path.name + ".tmp"
            ).exists()
        )


if __name__ == "__main__":
    unittest.main()
