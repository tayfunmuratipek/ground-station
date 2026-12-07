import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from app import database
from app.capture_pipeline import CapturePipeline
from app.iq_storage import IQStorage
from app.rtl_sdr_iq_source import RtlSdrCaptureError, RtlSdrIQSource


class TestRtlSdrIQSource(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def fake_source(self, script, **options):
        executable = self.root / "rtl_sdr-test"
        executable.write_text(f"#!{sys.executable}\n{script}\n", encoding="utf-8")
        executable.chmod(0o700)
        return RtlSdrIQSource(
            executable=executable, center_frequency_hz=145_800_000,
            sample_rate_hz=2_000_000, chunk_samples=1, **options,
        )

    def test_command_and_unsigned_iq_conversion(self):
        source = self.fake_source(
            "import os, sys, time\n"
            "assert sys.argv[1:] == ['-d', '2', '-f', '145800000', '-s', '2000000', "
            "'-p', '-3', '-n', '2', '-g', '21.0', '-']\n"
            "os.write(1, bytes([0])); time.sleep(0.02)\n"
            "os.write(1, bytes([127, 128, 255]))",
            device_index=2, gain_db=21, ppm=-3,
        )
        self.assertEqual(list(source.read_chunks(0.000001)), [b"\x80\xff", b"\x00\x7f"])
        self.assertEqual(source.get_metadata()["device_name"], "RTL-SDR Blog V4L")

    def test_short_read_does_not_pass_for_a_complete_capture(self):
        source = self.fake_source("import os; os.write(1, bytes([128, 128, 128]))")
        with self.assertRaisesRegex(RtlSdrCaptureError, "1 bytes short"):
            list(source.read_chunks(0.000001))

    def test_usb_failure_reports_stderr(self):
        source = self.fake_source("import sys; sys.stderr.write('USB unplugged'); sys.exit(4)")
        with self.assertRaisesRegex(RtlSdrCaptureError, "status 4: USB unplugged"):
            list(source.read_chunks(0.000001))

    def test_stalled_capture_times_out(self):
        source = self.fake_source("import time; time.sleep(10)", startup_grace_seconds=0.1)
        with self.assertRaisesRegex(RtlSdrCaptureError, "timed out"):
            list(source.read_chunks(0.000001))

    def test_cancelling_a_stream_reaps_the_receiver(self):
        stop_event = threading.Event()
        pid_path = self.root / "pid"
        source = self.fake_source(
            "import os, time\n"
            f"with open({str(pid_path)!r}, 'w') as f: f.write(str(os.getpid()))\n"
            "os.write(1, bytes([128, 128])); time.sleep(10)",
            stop_event=stop_event,
        )
        chunks = source.read_chunks(0.000001)
        self.addCleanup(chunks.close)
        self.assertEqual(next(chunks), b"\x00\x00")
        stop_event.set()
        with self.assertRaisesRegex(RtlSdrCaptureError, "cancelled"):
            next(chunks)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pid_path.read_text()), 0)

    def test_capture_pipeline_persists_converted_receiver_samples(self):
        self.enterContext(patch.object(database, "DATABASE_PATH", self.root / "station.db"))
        database.initialize_database()
        database.create_capture_session({
            "start_at": "2026-12-05T10:00:00+00:00",
            "end_at": "2026-12-05T10:01:00+00:00",
            "center_frequency_hz": 145_800_000, "low_hz": 145_800_000,
            "high_hz": 145_800_000, "bandwidth_hz": 2_000_000,
        }, "test-radio")
        source = self.fake_source(
            "import os; os.write(1, bytes([0, 127, 128, 255]))",
            norad_id=25544, satellite_name="ISS",
        )
        storage = IQStorage(base_dir=self.root / "raw", min_free_bytes=0)
        pipeline = CapturePipeline(iq_storage=storage, source_factory=lambda: source)

        result = pipeline.capture_segment("test-radio", duration_seconds=0.000001)
        self.assertEqual(result["status"], "completed")
        recording = storage.read_recording(result["recording"]["iq_file_path"])
        self.assertEqual(recording["metadata"]["source_type"], "rtl_sdr")
        self.assertEqual(recording["metadata"]["sample_format"], "ci8_interleaved")
        self.assertEqual(Path(recording["iq_file_path"]).read_bytes(), b"\x80\xff\x00\x7f")
