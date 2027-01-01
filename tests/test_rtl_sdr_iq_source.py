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
        self.root = Path(temporary.name).resolve()

    def fake_source(self, script, **options):
        executable = self.root / "rtl_sdr-test"
        executable.write_text(f"#!{sys.executable}\n{script}\n", encoding="utf-8")
        executable.chmod(0o700)
        options.setdefault("chunk_samples", 1)
        return RtlSdrIQSource(
            executable=executable, center_frequency_hz=145_800_000,
            sample_rate_hz=2_000_000, **options,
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
        with self.assertLogs("app.rtl_sdr_iq_source", level="INFO") as logs:
            self.assertEqual(list(source.read_chunks(0.000001)), [b"\x80\xff", b"\x00\x7f"])
        self.assertIsNotNone(source.first_iq_at)
        self.assertIsInstance(source.first_iq_latency_ms, int)
        self.assertGreaterEqual(source.first_iq_latency_ms, 0)
        self.assertTrue(any("attempt=initial" in line for line in logs.output))
        self.assertEqual(source.get_metadata()["device_name"], "RTL-SDR Blog V4L")

    def test_batches_short_pipe_reads_and_preserves_final_samples(self):
        source = self.fake_source(
            "import os, time\n"
            "for data in (bytes([0]), bytes([127, 128]), bytes([255, 0, 127]), bytes([128, 255, 0, 127])):\n"
            "    os.write(1, data); time.sleep(0.01)",
            chunk_samples=2,
        )
        self.assertEqual(list(source.read_chunks(0.0000025)), [
            b"\x80\xff\x00\x7f", b"\x80\xff\x00\x7f", b"\x80\xff",
        ])

    def test_recovered_recording_uses_retry_time_in_iq_sidecar(self):
        from datetime import datetime, timezone

        source = self.fake_source("pass", usb_power_recovery=True, norad_id=25544, satellite_name="ISS")
        started_at = datetime(2026, 12, 16, 20, 7, tzinfo=timezone.utc)
        retry_time = started_at.replace(second=16)

        def recovered_stream(duration_seconds):
            source.retry_started_at = retry_time
            source.first_iq_latency_ms = 876
            yield b"\x00\x00"

        storage = IQStorage(base_dir=self.root / "raw", min_free_bytes=0)
        pipeline = CapturePipeline(iq_storage=storage)
        with patch.object(source, "read_chunks", recovered_stream):
            recording = pipeline._write_source_recording(
                source, 60, metadata=source.get_metadata(), started_at=started_at,
            )
        self.assertEqual(recording["metadata"]["started_at"], retry_time.isoformat())
        self.assertTrue(recording["metadata"]["usb_power_recovered"])
        self.assertEqual(recording["metadata"]["first_iq_latency_ms"], 876)

    def test_recording_uses_first_iq_time_after_sdr_startup(self):
        from datetime import datetime, timezone

        source = self.fake_source("pass", norad_id=25544, satellite_name="ISS")
        reserved_at = datetime(2026, 12, 16, 20, 7, tzinfo=timezone.utc)
        first_iq_at = reserved_at.replace(second=4)

        def delayed_stream(duration_seconds):
            source.first_iq_at = first_iq_at
            source.first_iq_latency_ms = 1234
            yield b"\x00\x00"

        storage = IQStorage(base_dir=self.root / "raw", min_free_bytes=0)
        pipeline = CapturePipeline(iq_storage=storage)
        with patch.object(source, "read_chunks", delayed_stream):
            recording = pipeline._write_source_recording(
                source, 60, metadata=source.get_metadata(), started_at=reserved_at,
            )
        self.assertEqual(recording["metadata"]["started_at"], first_iq_at.isoformat())
        self.assertEqual(recording["metadata"]["first_iq_latency_ms"], 1234)

    def test_short_read_does_not_pass_for_a_complete_capture(self):
        source = self.fake_source("import os; os.write(1, bytes([128, 128, 128]))")
        with self.assertRaisesRegex(RtlSdrCaptureError, "1 bytes short"):
            list(source.read_chunks(0.000001))

    def test_usb_failure_reports_stderr(self):
        source = self.fake_source("import sys; sys.stderr.write('USB unplugged'); sys.exit(4)")
        with self.assertRaisesRegex(RtlSdrCaptureError, "status 4: USB unplugged"):
            list(source.read_chunks(0.000001))

    def test_temporary_usb_open_error_retries_once(self):
        marker = self.root / "usb-retried"
        source = self.fake_source(
            "import os, pathlib, sys\n"
            f"marker = pathlib.Path({str(marker)!r})\n"
            "if not marker.exists():\n"
            "    marker.touch()\n"
            "    sys.stderr.write('usb_open error -3')\n"
            "    sys.exit(1)\n"
            "count = int(sys.argv[sys.argv.index('-n') + 1])\n"
            "os.write(1, bytes([128, 128]) * count)",
            usb_power_recovery=True,
        )
        source.sample_rate_hz = 1
        with patch.object(source, "_cycle_usb_power") as cycle:
            data = b"".join(source.read_chunks(10))
        self.assertTrue(data)
        self.assertEqual(set(data), {0})
        cycle.assert_called_once()

    def test_stalled_capture_times_out(self):
        source = self.fake_source("import time; time.sleep(10)", startup_grace_seconds=0.1)
        with self.assertRaisesRegex(RtlSdrCaptureError, "timed out"):
            list(source.read_chunks(0.000001))

    def test_zero_byte_start_reaps_process_and_retries_once(self):
        started = self.root / "started"
        source = self.fake_source(
            "import os, pathlib, sys, time\n"
            f"marker = pathlib.Path({str(started)!r})\n"
            "if not marker.exists():\n"
            "    marker.write_text(str(os.getpid())); time.sleep(10)\n"
            "count = int(sys.argv[sys.argv.index('-n') + 1])\n"
            "os.write(1, bytes([128, 128]) * count)",
            usb_power_recovery=True, chunk_samples=131_072,
        )

        def cycle():
            with self.assertRaises(ProcessLookupError):
                os.kill(int(started.read_text()), 0)

        with patch.object(source, "FIRST_IQ_TIMEOUT_SECONDS", 0.3), \
                patch.object(source, "sample_rate_hz", 500), \
                patch.object(source, "_cycle_usb_power", side_effect=cycle) as cycle_usb:
            data = b"".join(source.read_chunks(1.0))
        cycle_usb.assert_called_once_with()
        self.assertIsNotNone(source.retry_started_at)
        self.assertGreater(len(data), 0)
        self.assertLess(len(data), 1000)
        self.assertEqual(len(data) % 2, 0)
        self.assertEqual(set(data), {0})

    def test_second_zero_byte_start_does_not_cycle_again(self):
        source = self.fake_source("import time; time.sleep(10)", usb_power_recovery=True)
        with patch.object(source, "FIRST_IQ_TIMEOUT_SECONDS", 0.08), \
                patch.object(source, "_cycle_usb_power") as cycle:
            with self.assertRaisesRegex(RtlSdrCaptureError, "produced 0 bytes"):
                list(source.read_chunks(0.5))
        cycle.assert_called_once_with()

    def test_first_iq_deadline_is_five_seconds(self):
        self.assertEqual(RtlSdrIQSource.FIRST_IQ_TIMEOUT_SECONDS, 3)

    def test_even_one_received_byte_disables_power_recovery(self):
        source = self.fake_source(
            "import os, time; os.write(1, b'X'); time.sleep(10)",
            usb_power_recovery=True, startup_grace_seconds=0.01,
        )
        with patch.object(source, "FIRST_IQ_TIMEOUT_SECONDS", 0.3), \
                patch.object(source, "_cycle_usb_power") as cycle:
            with self.assertRaisesRegex(RtlSdrCaptureError, "timed out after 1/"):
                list(source.read_chunks(0.32))
        cycle.assert_not_called()

    def test_power_recovery_skips_an_expired_recording_window(self):
        source = self.fake_source("import time; time.sleep(10)", usb_power_recovery=True)
        with patch.object(source, "FIRST_IQ_TIMEOUT_SECONDS", 0.1), \
                patch.object(source, "_cycle_usb_power", side_effect=lambda: threading.Event().wait(0.15)) as cycle:
            with self.assertRaisesRegex(RtlSdrCaptureError, "segment window has ended"):
                list(source.read_chunks(0.2))
        cycle.assert_called_once_with()
        self.assertIsNone(source.retry_started_at)

    def test_usb_power_cycle_refuses_other_attached_devices(self):
        for name, vendor, product in (
            ("usb1", "1d6b", "0002"), ("1-1", "2109", "3431"), ("1-1.1", "0bda", "2838"),
            ("2-2", "1234", "5678"),
        ):
            root = self.root / name
            root.mkdir()
            (root / "idVendor").write_text(vendor)
            (root / "idProduct").write_text(product)
        with self.assertRaisesRegex(RtlSdrCaptureError, "another USB device"):
            RtlSdrIQSource._usb_receiver_path(self.root)
        (self.root / "2-2" / "idVendor").unlink()
        self.assertEqual(RtlSdrIQSource._usb_receiver_path(self.root), self.root / "1-1.1")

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
