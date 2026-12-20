import tempfile
import unittest

from datetime import datetime, timezone
from pathlib import Path

from app.iq_storage import IQStorage
from app.iq_recovery_manifest import read_manifest


class IQInterruptionManifestTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)

        self.storage = IQStorage(
            base_dir=self.root,
            max_storage_bytes=1024 * 1024,
            min_free_bytes=0,
            chunk_size=4,
        )

        self.started_at = datetime.now(timezone.utc)

        self.metadata = {
            "norad_id": 57166,
            "satellite_name": "METEOR-M2 3",
            "center_frequency_hz": 137900000,
            "sample_rate_hz": 2000000,
            "sample_format": "ci8_interleaved",
            "device_name": "Synthetic test source",
        }

    def find_one(self, pattern):
        matches = list(self.root.rglob(pattern))
        self.assertEqual(len(matches), 1)
        return matches[0]

    def interrupted_capture(self):

        def chunks():
            yield b"\x01\x02\x03\x04"
            yield b"\x05\x06\x07\x08"
            raise KeyboardInterrupt("Simulated interruption")

        with self.assertRaises(KeyboardInterrupt):
            self.storage.write_recording(
                chunks(),
                self.metadata,
                started_at=self.started_at,
                recording_id="interrupted",
            )

    def test_manifest_exists_before_first_sample(self):

        def chunks():
            manifest = self.find_one(
                "*.recovery.json"
            )

            document = read_manifest(manifest)

            self.assertEqual(
                document["recording_id"],
                "before-samples",
            )

            self.assertFalse(document["iq_verified"])

            yield b"\x01\x02\x03\x04"

        self.storage.write_recording(
            chunks(),
            self.metadata,
            started_at=self.started_at,
            recording_id="before-samples",
        )

    def test_interruption_preserves_manifest(self):
        self.interrupted_capture()

        manifest = self.find_one("*.recovery.json")

        self.assertEqual(
            read_manifest(manifest)["recording_id"],
            "interrupted",
        )

    def test_interruption_preserves_iq_samples(self):
        self.interrupted_capture()

        partial = self.find_one("*.iq.partial")

        self.assertEqual(
            partial.read_bytes(),
            b"\x01\x02\x03\x04\x05\x06\x07\x08",
        )

    def test_interrupted_recording_not_marked_complete(self):
        self.interrupted_capture()

        self.assertEqual(
            list(self.root.rglob("*.iq")),
            [],
        )

        manifest = read_manifest(
            self.find_one("*.recovery.json")
        )

        self.assertFalse(manifest["iq_verified"])

    def test_interrupted_recording_preserves_rf_metadata(self):
        self.interrupted_capture()

        manifest = read_manifest(
            self.find_one("*.recovery.json")
        )

        metadata = manifest["metadata"]

        for key in (
            "norad_id",
            "sample_rate_hz",
            "center_frequency_hz",
            "sample_format",
        ):
            self.assertEqual(
                metadata[key],
                self.metadata[key],
            )

    def test_interrupted_recording_preserves_start_time(self):
        self.interrupted_capture()

        manifest = read_manifest(
            self.find_one("*.recovery.json")
        )

        self.assertEqual(
            manifest["started_at"],
            self.started_at.isoformat(),
        )

    def test_retry_cannot_overwrite_interrupted_recording(self):
        self.interrupted_capture()

        partial = self.find_one("*.iq.partial")
        manifest = self.find_one("*.recovery.json")

        original_iq = partial.read_bytes()
        original_manifest = manifest.read_bytes()

        from app.iq_storage import IQStorageError

        with self.assertRaises(IQStorageError):
            self.storage.write_recording(
                b"\x09\x0a",
                self.metadata,
                started_at=self.started_at,
                recording_id="interrupted",
            )

        self.assertEqual(
            partial.read_bytes(),
            original_iq,
        )

        self.assertEqual(
            manifest.read_bytes(),
            original_manifest,
        )


if __name__ == "__main__":
    unittest.main()
