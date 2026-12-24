import unittest
from concurrent.futures import Future
from unittest.mock import Mock, patch

from app.parallel_decode_executor import ParallelDecodeExecutor


def job(job_id, decoder, segment):
    return {
        "id": job_id,
        "decoder_name": decoder,
        "capture_segment_id": segment,
        "norad_id": 59051 if decoder == "satdump" else 12345,
    }


class ParallelDecodeTests(unittest.TestCase):

    def setUp(self):
        pool_patch = patch(
            "app.parallel_decode_executor.ProcessPoolExecutor"
        )
        self.pool = pool_patch.start().return_value
        self.addCleanup(pool_patch.stop)

        db_patch = patch("app.parallel_decode_executor.database")
        self.db = db_patch.start()
        self.addCleanup(db_patch.stop)

        self.pool.submit.side_effect = lambda *a: Future()

        self.ready = Mock(return_value=True)
        self.cleanup = Mock()
        self.dispatch = Mock()

        self.executor = ParallelDecodeExecutor(
            config={},
            config_path="test.json",
            cpu_ids=(1, 2, 3),
            ready=self.ready,
            cleanup=self.cleanup,
            recover_dispatches=self.dispatch,
            catalog_signature=lambda norad_id: None,
            max_workers=3,
        )

        self.db.get_retryable_decode_jobs.return_value = [
            job(1, "satdump", 100),
            job(2, "satdump", 101),
            job(3, "gr-satellites", 102),
            job(4, "lora", 102),
            job(5, "cw", 103),
            job(6, "orbcomm", 104),
        ]

    def test_three_workers_and_single_meteor(self):
        report = self.executor.execute_once()

        self.assertEqual(report["selected"], 3)
        self.assertEqual(set(self.executor.active), {1, 3, 5})

    def test_no_duplicate_submission(self):
        self.executor.execute_once()
        report = self.executor.execute_once()

        self.assertEqual(report["selected"], 0)
        self.assertEqual(self.pool.submit.call_count, 3)

    def test_stale_recovery_protects_active_jobs(self):
        self.executor.execute_once()
        self.executor.last_maintenance = 0
        self.executor.execute_once()

        args = self.db.recover_stale_decode_jobs.call_args.kwargs

        self.assertEqual(
            set(args["active_job_ids"]), {1, 3, 5}
        )

    def test_completed_worker_releases_slot(self):
        self.executor.execute_once()

        future, _ = self.executor.active[3]
        future.set_result({"status": "decoded"})

        self.db.get_retryable_decode_jobs.return_value = [
            job(2, "satdump", 101),
            job(4, "lora", 102),
            job(6, "orbcomm", 104),
        ]

        report = self.executor.execute_once()

        self.assertEqual(report["decoded"], 1)
        self.assertEqual(report["selected"], 1)
        self.assertEqual(set(self.executor.active), {1, 4, 5})

    def test_capture_guard_blocks_new_jobs(self):
        self.ready.return_value = False
        report = self.executor.execute_once()

        self.assertEqual(report["selected"], 0)
        self.pool.submit.assert_not_called()

    def test_cleanup_runs_during_active_decode(self):
        self.executor.execute_once()
        self.executor.last_maintenance = 0
        self.executor.execute_once()

        self.assertEqual(self.cleanup.call_count, 2)
        self.assertEqual(len(self.executor.active), 3)

    def test_shutdown(self):
        self.executor.close()

        self.pool.shutdown.assert_called_once_with(
            wait=True, cancel_futures=True
        )


    def test_broken_pool_is_rebuilt(self):
        from concurrent.futures.process import BrokenProcessPool

        self.executor.execute_once()

        future, _ = self.executor.active[1]
        future.set_exception(BrokenProcessPool("Worker crashed"))

        with patch.object(
            self.executor, "create_pool"
        ) as create_pool:
            report = self.executor.execute_once()

        self.assertEqual(report["errors"], 1)
        self.assertEqual(len(self.executor.active), 0)
        create_pool.assert_called_once()
        self.db.recover_pool_decode_jobs.assert_called_once_with(
            (1, 3, 5)
        )

        self.pool.shutdown.assert_called_once_with(
            wait=True, cancel_futures=True
        )

    def test_resource_pressure_limits_concurrency(self):
        with patch.object(
            self.executor,
            "resources_available",
            return_value=False,
        ):
            report = self.executor.execute_once()

        self.assertEqual(report["selected"], 1)
        self.assertEqual(set(self.executor.active), {1})

    def test_resources_recovered_restore_concurrency(self):
        with patch.object(
            self.executor,
            "resources_available",
            return_value=False,
        ):
            self.executor.execute_once()

        with patch.object(
            self.executor,
            "resources_available",
            return_value=True,
        ):
            report = self.executor.execute_once()

        self.assertEqual(report["selected"], 2)
        self.assertEqual(set(self.executor.active), {1, 3, 5})

    def test_stop_prevents_new_submissions(self):
        import threading

        stop = threading.Event()
        stop.set()

        report = self.executor.execute_once(stop_event=stop)

        self.assertEqual(report["selected"], 0)
        self.pool.submit.assert_not_called()


    def test_submit_failure_recovers_existing_pool_jobs(self):
        from concurrent.futures.process import BrokenProcessPool

        self.executor.max_workers = 1
        self.executor.execute_once()

        self.executor.max_workers = 3
        self.pool.submit.side_effect = BrokenProcessPool(
            "Submit failed"
        )

        with patch.object(self.executor, "create_pool"):
            report = self.executor.execute_once()

        self.assertEqual(report["errors"], 1)
        self.assertEqual(self.executor.active, {})
        self.db.recover_pool_decode_jobs.assert_called_once_with(
            (1,)
        )

    def test_pool_shutdown_precedes_database_recovery(self):
        self.executor.execute_once()
        events = []

        self.pool.shutdown.side_effect = (
            lambda **kwargs: events.append("shutdown")
        )

        self.db.recover_pool_decode_jobs.side_effect = (
            lambda ids: events.append("recover") or len(ids)
        )

        with patch.object(
            self.executor,
            "create_pool",
            side_effect=lambda: events.append("create") or Mock(),
        ):
            self.executor.recover_pool()

        self.assertEqual(
            events,
            ["shutdown", "recover", "create"],
        )

    def test_empty_pool_recovery_is_scoped(self):
        with patch.object(self.executor, "create_pool"):
            self.executor.recover_pool()

        self.db.recover_pool_decode_jobs.assert_called_once_with(())


if __name__ == "__main__":
    unittest.main()
