import logging

from app import database


logger = logging.getLogger(__name__)


class DecodeRetryExecutor:
    """
    Executes pending and retryable decode jobs.

    Capture scheduling and IQ recording are independent
    of this executor.

    Job ownership is acquired atomically by DecoderPipeline.
    """

    def __init__(self, decoder_pipeline, batch_size=20, *, recover_dispatches=None, live_priority=False, cleanup=None, ready=None, science_first=False):
        if decoder_pipeline is None:
            raise ValueError("Decoder pipeline is required")

        batch_size = int(batch_size)

        if batch_size <= 0:
            raise ValueError("Batch size must be positive")

        self.decoder_pipeline = decoder_pipeline
        self.batch_size = batch_size
        self.live_priority = live_priority
        self.cleanup = cleanup
        self.ready = ready
        self._prefer_telemetry = True
        self.science_first = science_first
        self._science_turn = 0
        self.recover_dispatches = recover_dispatches

    def execute_once(self, stop_event=None):
        if self.recover_dispatches is not None:
            database.recover_stale_decode_jobs()
            self.recover_dispatches(stop_event=stop_event, limit=self.batch_size)

        if self.cleanup is not None:
            try:
                self.cleanup()
            except Exception:
                logger.exception("Live IQ cleanup deferred")

        if self.ready is not None and not self.ready():
            # Doppler needs a loaded orbit catalog. Do not spend a retry on startup.
            jobs = []
        elif self.live_priority and self.science_first:
            prefer_science = self._science_turn < 3

            jobs = database.get_retryable_decode_jobs(
                limit=1,
                prefer_science=prefer_science,
            )

            if jobs:
                self._science_turn = (self._science_turn + 1) % 4
            else:
                self._science_turn = 0

        elif self.live_priority:
            # Reconsider fresh telemetry after each job. Reserve alternate
            # turns for the oldest eligible job, including due retries.
            jobs = database.get_retryable_decode_jobs(
                limit=1, prefer_telemetry=self._prefer_telemetry,
            )
            if jobs:
                self._prefer_telemetry = not self._prefer_telemetry
            else:
                self._prefer_telemetry = True
        else:
            jobs = database.get_retryable_decode_jobs(limit=self.batch_size)

        report = {
            "selected": len(jobs),
            "processed": 0,
            "decoded": 0,
            "partial": 0,
            "unsupported": 0,
            "failed": 0,
            "skipped": 0,
            "errors": 0,
            "deferred": 0,
        }

        for index, job in enumerate(jobs):
            if stop_event is not None and stop_event.is_set():
                report["deferred"] = len(jobs) - index
                break

            # Newly completed IQ must reach the queue even during a long retry batch.
            if index > 0 and self.recover_dispatches is not None:
                self.recover_dispatches(stop_event=stop_event, limit=self.batch_size)

            job_id = job["id"]

            try:
                result = self.decoder_pipeline.retry_decode_job(
                    job_id
                )

                if result.get("already_processed"):
                    report["skipped"] += 1
                    continue

                status = result.get("status")

                if status not in (
                    "decoded",
                    "partial",
                    "unsupported",
                    "failed",
                ):
                    raise RuntimeError(
                        f"Unexpected decode result: {status!r}"
                    )

                report["processed"] += 1
                report[status] += 1

                logger.info(
                    "Decode retry job %s finished: %s",
                    job_id,
                    status,
                )

            except Exception:
                report["errors"] += 1

                logger.exception(
                    "Decode retry job %s raised an exception",
                    job_id,
                )

        return report
