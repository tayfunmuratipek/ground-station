import threading
import unittest
from unittest.mock import Mock, patch

from app import main


class TestServiceLoops(unittest.TestCase):

    def test_recording_runtime_not_counted_as_wakeup_delay(self):
        executor = Mock()
        def execute():
            if executor.execute_once.call_count == 2:
                main.running = False
            return {"status": "idle"}
        executor.execute_once.side_effect = execute
        with patch.object(main, "running", True), patch.object(main, "run_maintenance_loop"), \
                patch.object(main, "time") as clock, patch.object(main.logging, "info") as info:
            clock.monotonic.side_effect = [0, 0, 90, 90.25, 151]
            main.run_service_loops(Mock(), Mock(), executor, Mock())
        self.assertEqual(info.call_args.args[-2:], (250, 60750))

    def test_hardware_capture_requires_explicit_live_mode_and_executable(self):
        with patch("app.main.shutil.which", return_value=None) as which:
            self.assertIsNone(main.live_capture_source({"enabled": True}))
            which.assert_not_called()
            with self.assertRaisesRegex(ValueError, "requires sdr.enabled"):
                main.live_capture_source({"enabled": False, "capture_mode": "live"})
            with self.assertRaisesRegex(RuntimeError, "RTL-SDR Blog V4L"):
                main.live_capture_source({"enabled": True, "capture_mode": "live"})

    def test_live_capture_uses_configured_startup_grace(self):
        with patch("app.main.shutil.which", return_value="/usr/local/bin/rtl_sdr"):
            config = {"enabled": True, "capture_mode": "live", "startup_grace_seconds": 15}
            source = main.live_capture_source(config)(center_frequency_hz=436_445_000)
            self.assertEqual(source.startup_grace_seconds, 15)
            with self.assertRaisesRegex(ValueError, "startup grace"):
                main.live_capture_source({**config, "startup_grace_seconds": -1})

    def test_capture_runs_while_pass_prediction_is_blocked(self):
        pass_started = threading.Event()
        release_pass = threading.Event()
        capture_ran = threading.Event()
        tracker = Mock()
        scheduler = Mock()
        executor = Mock()
        decode_worker = Mock()

        def predict_passes(**kwargs):
            pass_started.set()
            release_pass.wait(timeout=2)

        def capture():
            if pass_started.wait(timeout=2) and not release_pass.is_set():
                capture_ran.set()
            main.running = False
            return {"status": "idle"}

        def stop_decoder(timeout=None):
            release_pass.set()
            return True

        tracker.find_passes.side_effect = predict_passes
        executor.execute_once.side_effect = capture
        decode_worker.stop.side_effect = stop_decoder

        with patch.object(main, "running", True):
            main.run_service_loops(tracker, scheduler, executor, decode_worker)

        self.assertTrue(capture_ran.is_set())
        decode_worker.start.assert_called_once_with()
        decode_worker.stop.assert_called_once_with(timeout=main.WORKER_SHUTDOWN_GRACE_SECONDS)
        scheduler.generate_schedule.assert_not_called()

    def test_maintenance_updates_schedule_after_pass_prediction(self):
        stop_event = threading.Event()
        calls = Mock()
        tracker = calls.tracker
        scheduler = calls.scheduler
        scheduler.generate_schedule.side_effect = stop_event.set

        with patch.object(main, "run_retention_report") as retention:
            main.run_maintenance_loop(tracker, scheduler, stop_event)

        self.assertEqual(
            [call[0] for call in calls.mock_calls],
            ["tracker.update", "tracker.find_passes", "scheduler.generate_schedule"],
        )
        retention.assert_not_called()
