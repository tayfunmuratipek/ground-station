import json
import logging
import signal
import time

from pathlib import Path
from datetime import datetime, timezone
from app.capture_segment_manager import CaptureSegmentManager
from app.database import (
    initialize_database,
    configure_database,
    recover_interrupted_capture_sessions,
    recover_interrupted_decode_jobs,
)
from app.satellite_tracker import SatelliteTracker
from app.frequency_tracker import FrequencyTracker
from app.runtime_planner import RuntimePlanner
from app.listening_scheduler import ListeningScheduler
from app.capture_executor import CaptureExecutor
from app.capture_pipeline import CapturePipeline
from app.retention import run_retention_report
from app.iq_storage import IQStorage
from app.decoder_registry import DecoderRegistry
from app.decoder_pipeline import DecoderPipeline
from app.decode_retry_executor import DecodeRetryExecutor
from app.decode_retry_worker import DecodeRetryWorker
from app.gr_satellites_decoder import register_gr_satellites_decoder

PROJECT_DIR = Path("/opt/ground-station")
CONFIG_PATH = PROJECT_DIR / "config" / "station.json"

CATALOG_INTERVAL = 2 * 60 * 60
PASS_INTERVAL = 30 * 60
SCHEDULE_INTERVAL = 5 * 60
CAPTURE_INTERVAL = 10
RETENTION_INTERVAL = 24 * 60 * 60

running = True


def handle_shutdown(signum, frame):
    global running
    logging.info("Shutdown signal received: %s", signum)
    running = False


def load_config():
    with CONFIG_PATH.open("r", encoding="utf-8") as file:
        return json.load(file)


def setup_logging(config):
    log_config = config["logging"]
    log_dir = Path(log_config["directory"])
    log_dir.mkdir(parents=True, exist_ok=True)

    logging.basicConfig(
        level=getattr(logging, log_config["level"].upper()),
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.FileHandler(log_dir / "ground-station.log"),
            logging.StreamHandler(),
        ],
    )


def prepare_storage(config):
    for directory in config["storage"].values():
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        logging.info("Storage ready: %s", path)


def run_task(name, callback):
    try:
        result = callback()

        if isinstance(result, dict):
            summary = {
                key: result[key]
                for key in ("status", "generated_at", "receiver", "statistics")
                if key in result
            }
            if "tasks" in result:
                summary["task_count"] = len(result["tasks"])
            if "rf_windows" in result:
                summary["rf_window_count"] = len(result["rf_windows"])
            logging.info("%s completed: %s", name, summary)
        else:
            logging.info("%s completed", name)

        return True
    except Exception:
        logging.exception("%s failed", name)
        return False


def start_ground_station():
    global running

    signal.signal(signal.SIGTERM, handle_shutdown)
    signal.signal(signal.SIGINT, handle_shutdown)

    config = load_config()
    setup_logging(config)

    station = config["station"]

    logging.info("====================================")
    logging.info("Starting %s", station["name"])
    logging.info("Version: %s", station["version"])
    logging.info("Hostname: %s", station["hostname"])
    logging.info("====================================")

    prepare_storage(config)

    database_path = (
        Path(config["storage"]["database_dir"])
        / "groundstation.db"
    )
    configure_database(database_path)

    initialize_database()
    logging.info("Database initialized successfully")

    recovered_decode_jobs = recover_interrupted_decode_jobs()

    logging.info(
        "Interrupted decode job recovery completed: %s job(s) recovered",
        recovered_decode_jobs,
    )
    if config["sdr"]["enabled"]:
        logging.warning(
            "SDR is enabled in configuration, but real capture "
            "is not implemented."
        )
    else:
        logging.info("SDR disabled - hardware not connected")

    tracker = SatelliteTracker(config_path=str(CONFIG_PATH))
    scheduler = ListeningScheduler(
        database_path=database_path,
        output_path=(
            Path(config["storage"]["archive_dir"])
            / "listening_schedule.json"
        ),
    )

    frequency_tracker = FrequencyTracker(tracker)
    planner = RuntimePlanner(
        frequency_tracker=frequency_tracker,
        guard_hz=config["sdr"].get("rf_guard_hz", 0),
        estimate_doppler_bounds=True,
    )

    iq_storage = IQStorage(
        base_dir=config["storage"]["raw_dir"],
    )

    segment_manager = CaptureSegmentManager()

    decoder_registry = DecoderRegistry()
    register_gr_satellites_decoder(decoder_registry)

    decoder_pipeline = DecoderPipeline(
        registry=decoder_registry,
        iq_storage=iq_storage,
    )

    capture_pipeline = CapturePipeline(
        segment_manager=segment_manager,
        iq_storage=iq_storage,
        decoder_pipeline=decoder_pipeline,
    )

    decode_retry_executor = DecodeRetryExecutor(
        decoder_pipeline=decoder_pipeline,
        batch_size=20,
        recover_dispatches=capture_pipeline.recover_pending_decode_dispatches,
    )

    decode_retry_worker = DecodeRetryWorker(
        executor=decode_retry_executor,
        interval_seconds=10,
    )

    recovered_recordings = capture_pipeline.recover_interrupted_recordings()
    logging.info("Interrupted IQ recordings linked: %s", recovered_recordings)
    recovered_sessions = recover_interrupted_capture_sessions()

    logging.info(
        "Interrupted capture recovery completed: %s session(s) recovered",
        recovered_sessions,
    )

    executor = CaptureExecutor(
        planner=planner,
        dry_run=True,
        segment_manager=segment_manager,
        iq_storage=iq_storage,
        pipeline=capture_pipeline,
    )

    logging.info("Ground Station components initialized")
    logging.info("Operating mode: DRY RUN")

    now = time.monotonic()

    next_catalog = now
    next_pass = now
    next_schedule = now
    next_capture = now
    next_retention = now

    tracker_ready = False

    try:
        if running:
            decode_retry_worker.start()

        while running:
            cycle_start = time.monotonic()

            if cycle_start >= next_catalog:
                success = run_task(
                    "Satellite catalog update",
                    lambda: tracker.update(force=False),
                )
                next_catalog = cycle_start + (
                    CATALOG_INTERVAL if success else 300
                )

                if success:
                    tracker_ready = True
                    next_pass = min(next_pass, cycle_start)

            if running and tracker_ready and cycle_start >= next_pass:
                run_task(
                    "Satellite pass prediction",
                    lambda: tracker.find_passes(
                        hours=24,
                        minimum_elevation=10,
                        sample_minutes=5,
                    ),
                )
                next_pass = cycle_start + PASS_INTERVAL

            if running and cycle_start >= next_schedule:
                run_task(
                    "Listening schedule generation",
                    scheduler.generate_schedule,
                )
                next_schedule = cycle_start + SCHEDULE_INTERVAL

            if running and cycle_start >= next_capture:
                try:
                    result = executor.execute_once()

                    if result["status"] not in ("idle", "waiting"):
                        logging.info(
                            "Capture executor: status=%s session=%s",
                            result["status"],
                            result.get("session_key"),
                        )

                except Exception:
                    logging.exception("Capture executor check failed")

                next_capture = cycle_start + CAPTURE_INTERVAL

            if running and cycle_start >= next_retention:
                success = run_task(
                    "Retention cleanup",
                    lambda: run_retention_report(delete=True),
                )

                next_retention = cycle_start + (
                    RETENTION_INTERVAL if success else 300
                )

            sleep_until = min(
                next_catalog,
                next_pass if tracker_ready else next_catalog,
                next_schedule,
                next_capture,
                next_retention,
            )

            sleep_seconds = max(
                0.1,
                min(1.0, sleep_until - time.monotonic()),
            )

            if running:
                time.sleep(sleep_seconds)

    finally:
        decode_retry_worker.stop()

    logging.info("Ground Station stopped cleanly")


if __name__ == "__main__":
    try:
        start_ground_station()
    except Exception:
        logging.exception("Ground Station startup failed")
        raise
