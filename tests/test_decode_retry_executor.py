import unittest
from unittest.mock import Mock, call, patch

from app.decode_retry_executor import DecodeRetryExecutor


class TestDecodeRetryExecutor(unittest.TestCase):

    def setUp(self):
        self.pipeline = Mock()

        self.executor = DecodeRetryExecutor(
            decoder_pipeline=self.pipeline,
            batch_size=20,
        )

        self.database_patch = patch(
            "app.decode_retry_executor.database"
            ".get_retryable_decode_jobs"
        )

        self.get_jobs = self.database_patch.start()
        self.addCleanup(self.database_patch.stop)

    def test_invalid_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            DecodeRetryExecutor(None)

        for batch_size in (0, -1, -20):
            with self.subTest(batch_size=batch_size):
                with self.assertRaises(ValueError):
                    DecodeRetryExecutor(
                        self.pipeline,
                        batch_size=batch_size,
                    )

    def test_empty_queue_does_not_call_decoder(self):
        self.get_jobs.return_value = []

        report = self.executor.execute_once()

        self.assertEqual(
            report,
            {
                "selected": 0,
                "processed": 0,
                "decoded": 0,
                "partial": 0,
                "unsupported": 0,
                "failed": 0,
                "skipped": 0,
                "errors": 0,
                "deferred": 0,
            },
        )

        self.get_jobs.assert_called_once_with(limit=20)

        self.pipeline.retry_decode_job.assert_not_called()

    def test_batch_size_and_all_result_statuses(self):
        executor = DecodeRetryExecutor(
            self.pipeline,
            batch_size=4,
        )

        self.get_jobs.return_value = [
            {"id": 101},
            {"id": 102},
            {"id": 103},
            {"id": 104},
        ]

        self.pipeline.retry_decode_job.side_effect = [
            {"status": "decoded"},
            {"status": "partial"},
            {"status": "unsupported"},
            {"status": "failed"},
        ]

        report = executor.execute_once()

        self.get_jobs.assert_called_once_with(limit=4)

        self.assertEqual(
            self.pipeline.retry_decode_job.call_args_list,
            [
                call(101),
                call(102),
                call(103),
                call(104),
            ],
        )

        self.assertEqual(
            report,
            {
                "selected": 4,
                "processed": 4,
                "decoded": 1,
                "partial": 1,
                "unsupported": 1,
                "failed": 1,
                "skipped": 0,
                "errors": 0,
                "deferred": 0,
            },
        )

    def test_dispatch_is_rechecked_between_jobs(self):
        actions = Mock()
        actions.decoder.return_value = {"status": "partial"}
        self.pipeline.retry_decode_job = actions.decoder
        self.get_jobs.return_value = [{"id": 101}, {"id": 102}]
        executor = DecodeRetryExecutor(
            self.pipeline, batch_size=2, recover_dispatches=actions.dispatch,
        )

        with patch("app.decode_retry_executor.database.recover_stale_decode_jobs"):
            report = executor.execute_once()

        self.assertEqual(actions.mock_calls, [
            call.dispatch(stop_event=None, limit=2),
            call.decoder(101),
            call.dispatch(stop_event=None, limit=2),
            call.decoder(102),
        ])
        self.assertEqual(report["processed"], 2)

    def test_already_processed_jobs_are_skipped(self):
        self.get_jobs.return_value = [
            {"id": 101},
            {"id": 102},
        ]

        self.pipeline.retry_decode_job.side_effect = [
            {
                "status": "processing",
                "already_processed": True,
            },
            {
                "status": "decoded",
                "already_processed": True,
            },
        ]

        report = self.executor.execute_once()

        self.assertEqual(report["selected"], 2)
        self.assertEqual(report["processed"], 0)
        self.assertEqual(report["skipped"], 2)
        self.assertEqual(report["decoded"], 0)
        self.assertEqual(report["errors"], 0)

    def test_job_exception_does_not_stop_remaining_jobs(self):
        self.get_jobs.return_value = [
            {"id": 101},
            {"id": 102},
            {"id": 103},
        ]

        self.pipeline.retry_decode_job.side_effect = [
            RuntimeError("Unexpected decoder failure"),
            {"status": "decoded"},
            {"status": "failed"},
        ]

        with self.assertLogs(
            "app.decode_retry_executor",
            level="ERROR",
        ) as logs:
            report = self.executor.execute_once()

        self.assertEqual(
            self.pipeline.retry_decode_job.call_args_list,
            [
                call(101),
                call(102),
                call(103),
            ],
        )

        self.assertEqual(report["selected"], 3)
        self.assertEqual(report["processed"], 2)
        self.assertEqual(report["decoded"], 1)
        self.assertEqual(report["failed"], 1)
        self.assertEqual(report["errors"], 1)

        self.assertIn(
            "Decode retry job 101 raised an exception",
            "\n".join(logs.output),
        )

    def test_invalid_result_does_not_stop_remaining_jobs(self):
        self.get_jobs.return_value = [
            {"id": 101},
            {"id": 102},
            {"id": 103},
        ]

        self.pipeline.retry_decode_job.side_effect = [
            {"status": "invalid-status"},
            None,
            {"status": "decoded"},
        ]

        with self.assertLogs(
            "app.decode_retry_executor",
            level="ERROR",
        ):
            report = self.executor.execute_once()

        self.assertEqual(report["selected"], 3)
        self.assertEqual(report["processed"], 1)
        self.assertEqual(report["decoded"], 1)
        self.assertEqual(report["errors"], 2)

        self.assertEqual(
            self.pipeline.retry_decode_job.call_args_list,
            [
                call(101),
                call(102),
                call(103),
            ],
        )


if __name__ == "__main__":
    unittest.main()
