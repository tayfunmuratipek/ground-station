import hashlib
import tempfile
import unittest

from datetime import datetime, timezone
from pathlib import Path

from app.iq_recovery_manifest import write_manifest
from app.iq_partial_recovery import (
    inspect_partial,
    PartialIQRecoveryError,
)


class IQPartialRecoveryTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)

        self.iq = self.root / "capture_test.iq.partial"
        self.manifest = self.root / "capture_test.recovery.json"

        self.metadata = {
            "norad_id": 57166,
            "satellite_name": "METEOR-M2 3",
            "sample_rate_hz": 2000000,
            "center_frequency_hz": 137900000,
            "sample_format": "ci8_interleaved",
            "device_name": "Synthetic SDR",
        }

        self.started_at = datetime.now(timezone.utc)
        self.payload = b"\x01\x02\x03\x04" * 1000

        self.iq.write_bytes(self.payload)

    def create_manifest(self):
        write_manifest(
            self.manifest,
            "test",
            self.metadata,
            self.started_at,
        )

    def inspect(self):
        self.create_manifest()
        return inspect_partial(self.iq, self.manifest)

    def test_valid_partial(self):
        result = self.inspect()

        self.assertEqual(result["file_size_bytes"], 4000)
        self.assertEqual(result["sample_count"], 2000)

    def test_sha256(self):
        result = self.inspect()

        self.assertEqual(
            result["sha256"],
            hashlib.sha256(self.payload).hexdigest(),
        )

    def test_sample_duration(self):
        result = self.inspect()

        self.assertAlmostEqual(
            result["sample_duration_seconds"],
            0.001,
        )

    def test_not_marked_complete(self):
        result = self.inspect()

        self.assertFalse(result["capture_complete"])
        self.assertTrue(result["recovered_partial"])

    def test_original_checksum_not_claimed_verified(self):
        result = self.inspect()

        self.assertFalse(result["original_checksum_verified"])
        self.assertFalse(result["rf_signal_verified"])

    def test_actual_end_time_not_invented(self):
        result = self.inspect()

        self.assertIsNone(result["actual_end_time"])

    def test_original_files_unchanged(self):
        self.create_manifest()

        original_manifest = self.manifest.read_bytes()
        original_iq = self.iq.read_bytes()
        original_stat = self.iq.stat()

        inspect_partial(self.iq, self.manifest)

        self.assertEqual(self.iq.read_bytes(), original_iq)
        self.assertEqual(
            self.manifest.read_bytes(),
            original_manifest,
        )
        self.assertEqual(
            self.iq.stat().st_mtime_ns,
            original_stat.st_mtime_ns,
        )

    def test_empty_iq_rejected(self):
        self.iq.write_bytes(b"")

        with self.assertRaises(PartialIQRecoveryError):
            self.inspect()

    def test_incomplete_sample_rejected(self):
        self.iq.write_bytes(b"\x01\x02\x03")

        with self.assertRaises(PartialIQRecoveryError):
            self.inspect()

    def test_unsupported_format_rejected(self):
        self.metadata["sample_format"] = "unknown"

        with self.assertRaises(PartialIQRecoveryError):
            self.inspect()

    def test_invalid_sample_rate_rejected(self):
        self.metadata["sample_rate_hz"] = 0

        with self.assertRaises(PartialIQRecoveryError):
            self.inspect()

    def test_invalid_frequency_rejected(self):
        self.metadata["center_frequency_hz"] = -1

        with self.assertRaises(PartialIQRecoveryError):
            self.inspect()

    def test_recording_identity_mismatch(self):
        self.create_manifest()

        wrong = self.root / "capture_wrong.iq.partial"
        wrong.write_bytes(self.payload)

        with self.assertRaises(PartialIQRecoveryError):
            inspect_partial(wrong, self.manifest)

    def test_symbolic_link_rejected(self):
        self.create_manifest()

        original = self.root / "original.iq"
        self.iq.rename(original)
        self.iq.symlink_to(original)

        with self.assertRaises(PartialIQRecoveryError):
            inspect_partial(self.iq, self.manifest)

    def test_missing_manifest_rejected(self):
        with self.assertRaises(FileNotFoundError):
            inspect_partial(self.iq, self.manifest)


    def test_unfinalized_iq_is_recoverable(self):
        self.create_manifest()

        final_iq = self.root / "capture_test.iq"
        self.iq.rename(final_iq)

        result = inspect_partial(final_iq, self.manifest)

        self.assertTrue(result["recovered_partial"])
        self.assertFalse(result["capture_complete"])
        self.assertEqual(result["file_size_bytes"], len(self.payload))

    def test_finalized_recording_rejected(self):
        self.create_manifest()

        final_iq = self.root / "capture_test.iq"
        self.iq.rename(final_iq)

        (self.root / "capture_test.json").write_text("{}")

        with self.assertRaises(PartialIQRecoveryError):
            inspect_partial(final_iq, self.manifest)

    def test_ambiguous_recording_rejected(self):
        self.create_manifest()

        final_iq = self.root / "capture_test.iq"
        final_iq.write_bytes(self.payload)

        with self.assertRaises(PartialIQRecoveryError):
            inspect_partial(final_iq, self.manifest)

    def test_unfinalized_iq_preserves_original_bytes(self):
        self.create_manifest()

        final_iq = self.root / "capture_test.iq"
        self.iq.rename(final_iq)

        inspect_partial(final_iq, self.manifest)

        self.assertEqual(final_iq.read_bytes(), self.payload)

    def test_partial_with_finalized_metadata_rejected(self):
        self.create_manifest()

        (self.root / "capture_test.json").write_text("{}")

        with self.assertRaises(PartialIQRecoveryError):
            inspect_partial(self.iq, self.manifest)


    def test_partial_with_competing_final_iq_rejected(self):
        self.create_manifest()

        final_iq = self.root / "capture_test.iq"
        final_iq.write_bytes(self.payload)

        with self.assertRaises(PartialIQRecoveryError):
            inspect_partial(self.iq, self.manifest)

        self.assertEqual(self.iq.read_bytes(), self.payload)
        self.assertEqual(final_iq.read_bytes(), self.payload)

    def test_checksum_independent_of_chunk_size(self):
        self.create_manifest()

        first = inspect_partial(
            self.iq, self.manifest, chunk_size=17
        )

        second = inspect_partial(
            self.iq, self.manifest, chunk_size=1024
        )

        self.assertEqual(first["sha256"], second["sha256"])


if __name__ == "__main__":
    unittest.main()
