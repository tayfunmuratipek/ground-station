import logging
import math
import threading


logger = logging.getLogger(__name__)


class DecodeRetryWorker:
    """
    Runs the decode retry executor independently
    of the main ground station scheduling loop.
    """

    def __init__(self, executor, interval_seconds=10):
        if executor is None:
            raise ValueError("Decode retry executor is required")

        interval_seconds = float(interval_seconds)

        if (
            not math.isfinite(interval_seconds)
            or interval_seconds <= 0
        ):
            raise ValueError(
                "Retry interval must be finite and positive"
            )

        self.executor = executor
        self.interval_seconds = interval_seconds

        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._thread = None

    @property
    def is_running(self):
        with self._lifecycle_lock:
            return (
                self._thread is not None
                and self._thread.is_alive()
            )

    def start(self):
        with self._lifecycle_lock:
            if (
                self._thread is not None
                and self._thread.is_alive()
            ):
                return False

            self._stop_event.clear()

            self._thread = threading.Thread(
                target=self._run,
                name="decode-retry-worker",
                daemon=False,
            )

            self._thread.start()

            return True

    def stop(self, timeout=None):
        with self._lifecycle_lock:
            self._stop_event.set()

            thread = self._thread

        if thread is not None:
            thread.join(timeout=timeout)

        return thread is None or not thread.is_alive()

    def _run(self):
        logger.info("Decode retry worker started")

        try:
            while not self._stop_event.is_set():
                try:
                    report = self.executor.execute_once(
                        stop_event=self._stop_event,
                    )

                    if report["selected"] > 0:
                        logger.info(
                            "Decode retry batch: %s",
                            report,
                        )

                except Exception:
                    logger.exception(
                        "Decode retry worker cycle failed"
                    )

                if self._stop_event.wait(
                    self.interval_seconds
                ):
                    break

        finally:
            logger.info("Decode retry worker stopped")
