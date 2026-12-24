"""Bounded process-based decode dispatcher."""

import logging
import multiprocessing
import time
import shutil
from concurrent.futures.process import BrokenProcessPool
from concurrent.futures import ProcessPoolExecutor

from app import database
from app.decode_process import (
    initialize_decoder_process,
    execute_decode_job,
)

logger = logging.getLogger(__name__)


class ParallelDecodeExecutor:

    def __init__(
        self, config, config_path, cpu_ids, *,
        ready, cleanup, recover_dispatches,
        catalog_signature, science_first=False,
        max_workers=3,
    ):
        self.ready = ready
        self.cleanup = cleanup
        self.recover_dispatches = recover_dispatches
        self.catalog_signature = catalog_signature
        self.science_first = science_first
        self.max_workers = max_workers
        self.active = {}
        self.science_turn = 0
        self.last_maintenance = 0

        self.config = config
        self.config_path = str(config_path)
        self.cpu_ids = tuple(cpu_ids)
        self.pool = self.create_pool()

    def create_pool(self):
        return ProcessPoolExecutor(
            max_workers=self.max_workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=initialize_decoder_process,
            initargs=(self.config, self.config_path, self.cpu_ids),
        )

    def resources_available(self):
        storage = self.config.get("storage", {})
        limits = self.config.get("storage_limits", {})
        raw_dir = storage.get("raw_dir")

        if raw_dir:
            minimum = limits.get("raw_min_free_bytes", 15 * 1024**3)
            if shutil.disk_usage(raw_dir).free < minimum + 2 * 1024**3:
                return False

        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        if int(line.split()[1]) < 1536 * 1024:
                            return False
                        break
        except FileNotFoundError:
            pass

        return True

    def recover_pool(self, interrupted_job_ids=()):
        affected = tuple(sorted(
            set(self.active).union(interrupted_job_ids)
        ))

        logger.error(
            "Decoder process pool broken; rebuilding; affected jobs=%s",
            affected,
        )

        self.pool.shutdown(wait=True, cancel_futures=True)

        recovered = database.recover_pool_decode_jobs(affected)

        logger.info(
            "Decoder pool recovery completed: %s job(s) recovered",
            recovered,
        )

        self.active.clear()
        self.pool = self.create_pool()

    @staticmethod
    def is_meteor(job):
        return job["decoder_name"] == "satdump"

    def execute_once(self, stop_event=None):
        report = dict.fromkeys((
            "selected", "processed", "decoded", "partial",
            "unsupported", "failed", "skipped",
            "errors", "deferred",
        ), 0)

        for job_id, (future, job) in list(self.active.items()):
            if not future.done():
                continue

            del self.active[job_id]

            try:
                result = future.result()

                if result.get("already_processed"):
                    report["skipped"] += 1
                    continue

                status = result["status"]

                if status not in (
                    "decoded", "partial", "unsupported", "failed"
                ):
                    raise RuntimeError(
                        f"Unexpected decode status: {status}"
                    )

                report["processed"] += 1
                report[status] += 1

                logger.info(
                    "Parallel decode job %s finished: %s",
                    job_id, status,
                )

            except BrokenProcessPool:
                report["errors"] += 1
                self.recover_pool(interrupted_job_ids=(job_id,))
                return report

            except Exception:
                report["errors"] += 1
                logger.exception(
                    "Parallel decode job %s failed", job_id
                )

        if stop_event is not None and stop_event.is_set():
            return report

        now = time.monotonic()

        if now - self.last_maintenance >= 10:
            database.recover_stale_decode_jobs(
                active_job_ids=tuple(self.active),
            )

            self.recover_dispatches(
                stop_event=stop_event, limit=20
            )

            if self.cleanup is not None:
                try:
                    self.cleanup()
                except Exception:
                    logger.exception("IQ cleanup deferred")

            self.last_maintenance = now

        if not self.ready():
            return report

        slots = self.max_workers - len(self.active)

        if slots <= 0:
            return report

        meteor_active = any(
            self.is_meteor(job)
            for _, job in self.active.values()
        )

        active_segments = {
            job["capture_segment_id"]
            for _, job in self.active.values()
        }

        for _ in range(slots):
            # Keep one worker available for draining the queue even
            # when storage pressure prevents additional concurrency.
            if self.active and not self.resources_available():
                break

            if stop_event is not None and stop_event.is_set():
                break

            options = {"limit": 500}

            if self.science_first:
                options["prefer_science"] = self.science_turn < 3

            jobs = database.get_retryable_decode_jobs(**options)

            selected = None

            for job in jobs:
                if job["id"] in self.active:
                    continue

                if job["capture_segment_id"] in active_segments:
                    continue

                if meteor_active and self.is_meteor(job):
                    continue

                selected = job
                break

            if selected is None:
                break

            job_id = selected["id"]

            try:
                future = self.pool.submit(
                    execute_decode_job,
                    job_id,
                    self.catalog_signature(selected["norad_id"]),
                )
            except BrokenProcessPool:
                report["errors"] += 1
                self.recover_pool()
                return report

            self.active[job_id] = (future, selected)
            active_segments.add(selected["capture_segment_id"])

            if self.is_meteor(selected):
                meteor_active = True

            if self.science_first:
                self.science_turn = (self.science_turn + 1) % 4

            report["selected"] += 1

            logger.info(
                "Parallel decode submitted job=%s decoder=%s active=%s/%s",
                job_id,
                selected["decoder_name"],
                len(self.active),
                self.max_workers,
            )

        return report

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)
