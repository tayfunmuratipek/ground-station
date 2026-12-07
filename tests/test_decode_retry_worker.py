import threading
import unittest
from unittest.mock import Mock

from app.decode_retry_worker import DecodeRetryWorker


class TestDecodeRetryWorker(unittest.TestCase):

    def setUp(self):
        self.executor = Mock()
        self.executor.execute_once.return_value = {
            "selected": 0,
        }

    def create_worker(self, interval_seconds=0.01):
        worker = DecodeRetryWorker(
            executor=self.executor,
            interval_seconds=interval_seconds,
        )

        self.addCleanup(worker.stop)

        return worker

    def test_invalid_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            DecodeRetryWorker(executor=None)

        for interval in (
            0,
            -1,
            float("nan"),
            float("inf"),
        ):
            with self.subTest(interval=interval):
                with self.assertRaises(ValueError):
                    DecodeRetryWorker(
                        executor=self.executor,
                        interval_seconds=interval,
                    )

    def test_worker_starts_and_stops(self):
        executed = threading.Event()

        def execute_once(stop_event=None):
            executed.set()
            return {"selected": 0}

        self.executor.execute_once.side_effect = execute_once

        worker = self.create_worker()

        self.assertFalse(worker.is_running)
        self.assertTrue(worker.start())
        self.assertTrue(executed.wait(timeout=3))
        self.assertTrue(worker.is_running)

        self.assertTrue(worker.stop())
        self.assertFalse(worker.is_running)

    def test_duplicate_start_is_rejected(self):
        worker = self.create_worker()

        self.assertTrue(worker.start())
        self.assertFalse(worker.start())

        worker.stop()

        self.assertFalse(worker.is_running)

    def test_worker_passes_shutdown_event_to_executor(self):
        executed = threading.Event()
        received_events = []

        def execute_once(stop_event=None):
            received_events.append(stop_event)
            executed.set()

            if stop_event is not None:
                stop_event.wait(timeout=3)

            return {"selected": 0}

        self.executor.execute_once.side_effect = execute_once

        worker = self.create_worker()

        worker.start()

        self.assertTrue(executed.wait(timeout=3))

        worker.stop()

        self.assertEqual(len(received_events), 1)
        self.assertIsNotNone(received_events[0])
        self.assertTrue(received_events[0].is_set())
        self.assertFalse(worker.is_running)

    def test_worker_continues_after_executor_exception(self):
        recovered = threading.Event()
        calls = []

        def execute_once(stop_event=None):
            calls.append(1)

            if len(calls) == 1:
                raise RuntimeError("Temporary executor failure")

            recovered.set()

            return {"selected": 0}

        self.executor.execute_once.side_effect = execute_once

        worker = self.create_worker()

        with self.assertLogs(
            "app.decode_retry_worker",
            level="ERROR",
        ):
            worker.start()

            self.assertTrue(recovered.wait(timeout=3))

            worker.stop()

        self.assertGreaterEqual(len(calls), 2)
        self.assertFalse(worker.is_running)

    def test_timed_stop_reports_active_worker_without_allowing_duplicate_start(self):
        entered = threading.Event()
        release = threading.Event()

        def execute_once(stop_event=None):
            entered.set()
            release.wait(timeout=3)
            return {"selected": 0}

        self.executor.execute_once.side_effect = execute_once
        worker = self.create_worker()
        self.addCleanup(release.set)
        worker.start()
        self.assertTrue(entered.wait(timeout=3))
        self.assertFalse(worker.stop(timeout=0))
        self.assertTrue(worker.is_running)
        self.assertFalse(worker.start())
        release.set()
        self.assertTrue(worker.stop(timeout=3))

    def test_worker_can_restart_after_stop(self):
        worker = self.create_worker()

        self.assertTrue(worker.start())
        self.assertTrue(worker.stop())
        self.assertFalse(worker.is_running)

        self.assertTrue(worker.start())
        self.assertTrue(worker.is_running)

        self.assertTrue(worker.stop())
        self.assertFalse(worker.is_running)


if __name__ == "__main__":
    unittest.main()
