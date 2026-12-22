import ast
import unittest

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.parallel_decode_executor import ParallelDecodeExecutor


class MeteorDispatchPolicyTests(unittest.TestCase):

    def setUp(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "main.py"
        ).read_text()

        self.tree = ast.parse(source)
        self.tracker = SimpleNamespace(satellites={44349: object()})
        self.guard = Mock(return_value=True)

    def ready_callback(self, executor_name):
        calls = [
            node for node in ast.walk(self.tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == executor_name
        ]

        self.assertEqual(len(calls), 1)

        ready = next(
            keyword.value
            for keyword in calls[0].keywords
            if keyword.arg == "ready"
        )

        return eval(
            compile(ast.Expression(ready), "<ready>", "eval"),
            {
                "tracker": self.tracker,
                "meteor_capture_guard": self.guard,
                "source_factory": True,
            },
        )

    def test_parallel_ready_during_meteor_capture(self):
        ready = self.ready_callback("ParallelDecodeExecutor")

        self.assertTrue(ready())
        self.guard.assert_not_called()

    def test_parallel_waits_for_catalog(self):
        self.tracker.satellites = {}

        ready = self.ready_callback("ParallelDecodeExecutor")

        self.assertFalse(ready())

    def test_serial_preserves_meteor_protection(self):
        ready = self.ready_callback("DecodeRetryExecutor")

        self.assertFalse(ready())

        self.guard.return_value = False

        self.assertTrue(ready())

    def test_parallel_dispatches_during_meteor_capture(self):
        ready = self.ready_callback("ParallelDecodeExecutor")

        with patch(
            "app.parallel_decode_executor.ProcessPoolExecutor"
        ) as pool, patch(
            "app.parallel_decode_executor.database"
        ) as db:

            db.get_retryable_decode_jobs.return_value = [{
                "id": 10478,
                "decoder_name": "science_beacon",
                "capture_segment_id": 75655,
                "norad_id": 44349,
            }]

            executor = ParallelDecodeExecutor(
                config={},
                config_path="test.json",
                cpu_ids=(1, 2, 3),
                max_workers=3,
                ready=ready,
                cleanup=Mock(),
                recover_dispatches=Mock(),
                catalog_signature=lambda norad_id: None,
            )

            with patch.object(
                executor,
                "resources_available",
                return_value=True,
            ):
                report = executor.execute_once()

            self.assertEqual(report["selected"], 1)
            self.assertIn(10478, executor.active)
            pool.return_value.submit.assert_called_once()
            self.guard.assert_not_called()


if __name__ == "__main__":
    unittest.main()
