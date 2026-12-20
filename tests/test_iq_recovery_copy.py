import hashlib
import tempfile
import unittest

from datetime import datetime, timezone
from pathlib import Path

from app.iq_storage import IQStorage
from app.iq_recovery_manifest import write_manifest
from app.iq_recovery_copy import create_recovery_copy
from app.iq_partial_recovery import PartialIQRecoveryError


class IQRecoveryCopyTests(unittest.TestCase):

    def setUp(self):

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)

        self.storage = IQStorage(
            base_dir=self.root,
            max_storage_bytes=8 * 1024 * 1024,
            min_free_bytes=0,
            chunk_size=4096,
        )

        self.started_at = datetime.now(timezone.utc)

        self.metadata = {
            "norad_id": 57166,
            "satellite_name": "METEOR-M2 3",
            "sample_rate_hz": 2000000,
            "center_frequency_hz": 137900000,
            "sample_format": "ci8_interleaved",
            "device_name": "Synthetic SDR",
        }

        self.directory = self.storage._recording_directory(
            self.metadata, self.started_at
        )

        self.iq = (
            self.directory / "capture_test.iq.partial"
        )

        self.manifest = (
            self.directory / "capture_test.recovery.json"
        )

        self.payload = b"\x01\x02\x03\x04" * 1000

        self.iq.write_bytes(self.payload)

        write_manifest(
            self.manifest,
            "test",
            self.metadata,
            self.started_at,
        )

    def recover(self):
        return create_recovery_copy(
            self.storage,
            self.iq,
            self.manifest,
        )

    def test_recovery_copy_created(self):
        result = self.recover()

        self.assertTrue(
            Path(result["iq_file_path"]).is_file()
        )

        self.assertTrue(
            Path(result["metadata_file_path"]).is_file()
        )

    def test_decoder_compatible_recording(self):
        result = self.recover()

        verified = self.storage.read_recording(
            result["iq_file_path"]
        )

        self.assertEqual(
            verified["file_size_bytes"],
            len(self.payload),
        )

    def test_recovery_checksum(self):
        result = self.recover()

        self.assertEqual(
            result["sha256"],
            hashlib.sha256(self.payload).hexdigest(),
        )

    def test_recovered_bytes_match_original(self):
        result = self.recover()

        self.assertEqual(
            Path(result["iq_file_path"]).read_bytes(),
            self.payload,
        )

    def test_original_recording_identity(self):
        result = self.recover()

        self.assertEqual(
            result["metadata"]["original_recording_id"],
            "test",
        )

        self.assertEqual(
            result["metadata"]["recording_id"],
            "test_recovered",
        )

    def test_original_files_preserved(self):

        manifest = self.manifest.read_bytes()

        self.recover()

        self.assertEqual(
            self.iq.read_bytes(),
            self.payload,
        )

        self.assertEqual(
            self.manifest.read_bytes(),
            manifest,
        )

    def test_recovered_copy_is_independent(self):

        result = self.recover()

        self.assertNotEqual(
            self.iq.stat().st_ino,
            Path(result["iq_file_path"]).stat().st_ino,
        )

    def test_partial_capture_not_marked_complete(self):

        metadata = self.recover()["metadata"]

        self.assertTrue(metadata["recovered_partial"])
        self.assertFalse(metadata["capture_complete"])
        self.assertFalse(metadata["rf_signal_verified"])
        self.assertFalse(
            metadata["original_checksum_verified"]
        )

    def test_unknown_actual_end_time_preserved(self):

        metadata = self.recover()["metadata"]

        self.assertIsNone(metadata["actual_end_time"])

    def test_original_start_time_preserved(self):

        metadata = self.recover()["metadata"]

        self.assertEqual(
            metadata["started_at"],
            self.started_at.isoformat(),
        )

    def test_recovery_is_idempotent(self):

        first = self.recover()
        second = self.recover()

        self.assertEqual(
            first["iq_file_path"],
            second["iq_file_path"],
        )

        self.assertEqual(
            first["sha256"],
            second["sha256"],
        )

        self.assertEqual(
            len(list(self.root.rglob("*.iq"))),
            1,
        )

    def test_changed_original_not_silently_accepted(self):

        self.recover()

        self.iq.write_bytes(b"\x05\x06" * 2000)

        with self.assertRaises(PartialIQRecoveryError):
            self.recover()


    def test_original_segment_ownership_not_inherited(self):
        self.manifest.unlink()

        self.metadata["capture_segment_id"] = 12345

        write_manifest(
            self.manifest,
            "test",
            self.metadata,
            self.started_at,
        )

        result = self.recover()
        metadata = result["metadata"]

        self.assertEqual(
            metadata["original_capture_segment_id"],
            12345,
        )

        self.assertNotIn(
            "capture_segment_id",
            metadata,
        )

        from app.iq_recovery_manifest import read_manifest

        original = read_manifest(self.manifest)

        self.assertEqual(
            original["metadata"]["capture_segment_id"],
            12345,
        )


    def recover_for_segment(self, segment_id):
        return create_recovery_copy(
            self.storage,
            self.iq,
            self.manifest,
            recovery_segment_id=segment_id,
        )

    def test_recovery_segment_identity_assigned(self):
        result = self.recover_for_segment(200)

        self.assertEqual(
            result["metadata"]["capture_segment_id"],
            200,
        )

    def test_same_recovery_segment_is_idempotent(self):
        first = self.recover_for_segment(200)
        second = self.recover_for_segment(200)

        self.assertEqual(
            first["iq_file_path"],
            second["iq_file_path"],
        )

    def test_different_recovery_owner_rejected(self):
        self.recover_for_segment(200)

        with self.assertRaises(PartialIQRecoveryError):
            self.recover_for_segment(201)

    def test_original_segment_cannot_be_reused(self):
        self.manifest.unlink()
        self.metadata["capture_segment_id"] = 200

        write_manifest(
            self.manifest,
            "test",
            self.metadata,
            self.started_at,
        )

        with self.assertRaises(PartialIQRecoveryError):
            self.recover_for_segment(200)

    def test_invalid_recovery_segment_identity(self):
        for value in (0, -1, True, "200", 1.5):
            with self.subTest(value=value):
                with self.assertRaises(PartialIQRecoveryError):
                    self.recover_for_segment(value)

    def test_unowned_copy_cannot_be_silently_reassigned(self):
        self.recover()

        with self.assertRaises(PartialIQRecoveryError):
            self.recover_for_segment(200)

    def test_original_and_recovery_identities_preserved(self):
        self.manifest.unlink()
        self.metadata["capture_segment_id"] = 100

        write_manifest(
            self.manifest,
            "test",
            self.metadata,
            self.started_at,
        )

        result = self.recover_for_segment(200)
        metadata = result["metadata"]

        self.assertEqual(
            metadata["original_capture_segment_id"],
            100,
        )

        self.assertEqual(
            metadata["capture_segment_id"],
            200,
        )

    def test_invalid_partial_not_copied(self):

        self.iq.write_bytes(b"\x01")

        with self.assertRaises(PartialIQRecoveryError):
            self.recover()

        self.assertEqual(
            list(self.root.rglob("*.iq")),
            [],
        )


if __name__ == "__main__":
    unittest.main()
