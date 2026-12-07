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

    def __init__(self, decoder_pipeline, batch_size=20, *, recover_dispatches=None):
        if decoder_pipeline is None:
            raise ValueError("Decoder pipeline is required")

        batch_size = int(batch_size)

        if batch_size <= 0:
            raise ValueError("Batch size must be positive")

        self.decoder_pipeline = decoder_pipeline
        self.batch_size = batch_size
        self.recover_dispatches = recover_dispatches

    def execute_once(self, stop_event=None):
        if self.recover_dispatches is not None:
            database.recover_stale_decode_jobs()
            self.recover_dispatches(stop_event=stop_event, limit=self.batch_size)

        jobs = database.get_retryable_decode_jobs(
            limit=self.batch_size,
        )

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
