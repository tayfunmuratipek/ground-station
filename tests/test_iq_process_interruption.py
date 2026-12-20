import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from pathlib import Path
from app.iq_recovery_manifest import read_manifest


CHILD = """
import sys
import time

from pathlib import Path
from datetime import datetime, timezone
from app.iq_storage import IQStorage

root = Path(sys.argv[1])

storage = IQStorage(
    base_dir=root,
    max_storage_bytes=8 * 1024 * 1024,
    min_free_bytes=0,
    chunk_size=4096,
)

metadata = {
    "norad_id": 57166,
    "satellite_name": "METEOR-M2 3",
    "sample_rate_hz": 2000000,
    "center_frequency_hz": 137900000,
    "sample_format": "ci8_interleaved",
    "device_name": "Synthetic test SDR",
}

def chunks():
    yield bytes([1, 2]) * 32768
    yield bytes([3, 4]) * 32768

    (root / "ready").write_text("ready")

    while True:
        time.sleep(0.1)

storage.write_recording(
    chunks(),
    metadata,
    started_at=datetime.now(timezone.utc),
    recording_id="process-interruption",
)
"""


class IQProcessInterruptionTests(unittest.TestCase):

    def run_interruption(self, termination_signal):

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            process = subprocess.Popen(
                [sys.executable, "-c", CHILD, str(root)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            try:
                deadline = time.monotonic() + 10

                while not (root / "ready").exists():

                    if process.poll() is not None:
                        _, stderr = process.communicate()

                        self.fail(
                            stderr.decode(errors="replace")
                        )

                    if time.monotonic() >= deadline:
                        self.fail("Child readiness timeout")

                    time.sleep(0.02)

                os.kill(process.pid, termination_signal)

                process.communicate(timeout=5)

                self.assertEqual(
                    process.returncode,
                    -termination_signal,
                )

                manifests = list(
                    root.rglob("*.recovery.json")
                )

                partials = list(
                    root.rglob("*.iq.partial")
                )

                self.assertEqual(len(manifests), 1)
                self.assertEqual(len(partials), 1)

                manifest = read_manifest(manifests[0])

                self.assertEqual(
                    manifest["recording_id"],
                    "process-interruption",
                )

                self.assertEqual(
                    manifest["metadata"]["norad_id"],
                    57166,
                )

                self.assertEqual(
                    manifest["metadata"]["sample_rate_hz"],
                    2000000,
                )

                self.assertFalse(manifest["iq_verified"])

                payload = partials[0].read_bytes()

                expected = (
                    bytes([1, 2]) * 32768
                    + bytes([3, 4]) * 32768
                )

                self.assertEqual(len(payload), len(expected))

                self.assertEqual(
                    payload,
                    expected[:len(payload)],
                )

                self.assertEqual(
                    list(root.rglob("*.iq")),
                    [],
                )

                print(
                    f"\nSignal: {termination_signal.name}"
                    f" | Preserved bytes: {len(payload)}"
                    f" | Expected bytes: {len(expected)}"
                )

            finally:
                if process.poll() is None:
                    process.kill()

                process.communicate()

    def test_sigterm_preserves_recovery_evidence(self):
        self.run_interruption(signal.SIGTERM)

    def test_sigkill_preserves_recovery_evidence(self):
        self.run_interruption(signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
