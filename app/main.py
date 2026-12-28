import json
import logging
import math
import signal
import shutil
import threading
import time

from functools import partial
from pathlib import Path
from datetime import datetime, timezone
from app.capture_segment_manager import CaptureSegmentManager
from app.database import (
    meteor_capture_guard,
    initialize_database,
    configure_database,
    recover_interrupted_capture_sessions,
    recover_interrupted_decode_jobs,
    skip_live_audio_reviews,
)
from app.satellite_tracker import SatelliteTracker
from app.frequency_tracker import FrequencyTracker
from app.runtime_planner import RuntimePlanner
from app.listening_scheduler import ListeningScheduler
from app.capture_executor import CaptureExecutor
from app.capture_pipeline import CapturePipeline
from app.retention import run_retention_report
from app.live_iq import outstanding, reclaim, reclaim_low_space
from app.orbcomm_decoder import register_orbcomm_decoder
from app.iq_storage import IQStorage
from app.storage_volume import StorageVolume
from app.rtl_sdr_iq_source import RtlSdrIQSource
from app.decoder_registry import DecoderRegistry
from app.decoder_pipeline import DecoderPipeline
from app.decoder_factory import build_decoder_registry
from app.parallel_decode_executor import ParallelDecodeExecutor
from app.decode_process import orbital_snapshot
import os

from app.decode_retry_executor import DecodeRetryExecutor
from app.decode_retry_worker import DecodeRetryWorker
from app.gr_satellites_decoder import register_gr_satellites_decoder

PROJECT_DIR = Path("/opt/ground-station")
CONFIG_PATH = PROJECT_DIR / "config" / "station.json"

CATALOG_INTERVAL = 2 * 60 * 60
PASS_INTERVAL = 30 * 60
SCHEDULE_INTERVAL = 5 * 60
CAPTURE_INTERVAL = 10
WORKER_SHUTDOWN_GRACE_SECONDS = 5
RETENTION_INTERVAL = 5 * 60
SPACE_CHECK_INTERVAL = 60

running = True
capture_stop = threading.Event()


def handle_shutdown(signum, frame):
    global running
    logging.info("Shutdown signal received: %s", signum)
    running = False
    capture_stop.set()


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


def prepare_storage(config, recording_volume=None, scratch_volume=None):
    volumes = {"raw_dir": recording_volume, "decoder_scratch_dir": scratch_volume}
    for key, directory in config["storage"].items():
        path = (volumes.get(key) or StorageVolume()).prepare(directory)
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


def live_capture_source(sdr):
    mode = sdr.get("capture_mode", "dry_run")
    if mode == "dry_run":
        return None
    if mode != "live" or sdr.get("enabled") is not True:
        raise ValueError("Live capture requires sdr.enabled=true and sdr.capture_mode=live")

    executable = sdr.get("executable", "rtl_sdr")
    if not shutil.which(executable):
        raise RuntimeError(f"RTL-SDR Blog V4L capture program not found: {executable}")
    sample_rate = int(sdr.get("sample_rate_hz", 1_024_000))
    if not 0 < sample_rate < 2**32:
        raise ValueError("Invalid live SDR sample rate")
    startup_grace = float(sdr.get("startup_grace_seconds", 5))
    if not math.isfinite(startup_grace) or startup_grace < 0:
        raise ValueError("SDR startup grace must be finite and nonnegative")
    gain = sdr.get("gain_db")
    # Keep explicit station gain. Try a fixed value only for automatic LRPT.
    meteor_gain = sdr.get("meteor_gain_db", 28.0 if gain in (None, "auto") else gain)
    if meteor_gain not in (None, "auto"):
        meteor_gain = float(meteor_gain)
        if not math.isfinite(meteor_gain) or not 0 < meteor_gain <= 49.6:
            raise ValueError("Invalid Meteor tuner gain")
    return partial(
        RtlSdrIQSource,
        executable=executable,
        sample_rate_hz=sample_rate,
        startup_grace_seconds=startup_grace,
        usb_power_recovery=sdr.get("usb_power_recovery") is True,
        device_index=sdr.get("device_index", 0),
        gain_db=None if gain == "auto" else gain,
        meteor_gain_db=meteor_gain,
        ppm=sdr.get("ppm", 0),
        stop_event=capture_stop,
    )


def start_ground_station():
    global running

    capture_stop.clear()
    signal.signal(signal.SIGTERM, handle_shutdown)
    signal.signal(signal.SIGINT, handle_shutdown)

    config = load_config()
    sdr = dict(config["sdr"])
    # Narrow live windows keep capture, RF planning and recorded metadata in sync.
    if sdr.get("capture_mode") == "live":
        sdr["sample_rate_hz"] = int(sdr.get("sample_rate_hz", 1_024_000))
    source_factory = live_capture_source(sdr)
    setup_logging(config)

    station = config["station"]

    logging.info("====================================")
    logging.info("Starting %s", station["name"])
    logging.info("Version: %s", station["version"])
    logging.info("Hostname: %s", station["hostname"])
    logging.info("====================================")

    limits = config.get("storage_limits", {})
    recording_volume = StorageVolume(limits.get("raw_mount"), limits.get("raw_uuid"))
    scratch_volume = StorageVolume(limits.get("scratch_mount"), limits.get("scratch_uuid"))
    prepare_storage(config, recording_volume, scratch_volume)

    database_path = (
        Path(config["storage"]["database_dir"])
        / "groundstation.db"
    )
    configure_database(database_path, max_bytes=limits.get("database_max_bytes"))

    initialize_database()
    logging.info("Database initialized successfully")

    recovered_decode_jobs = recover_interrupted_decode_jobs()

    logging.info(
        "Interrupted decode job recovery completed: %s job(s) recovered",
        recovered_decode_jobs,
    )
    storage = config["storage"]
    tracker = SatelliteTracker(
        config_path=str(CONFIG_PATH),
        cache_dir=storage.get("satellites_dir") or storage.get("satellites")
        or "/var/lib/ground-station/satellites",
    )
    scheduler = ListeningScheduler(
        database_path=database_path,
        output_path=(
            Path(config["storage"]["archive_dir"])
            / "listening_schedule.json"
        ),
        window_bandwidth_hz=(
            source_factory.keywords["sample_rate_hz"]
            if source_factory else 2_000_000
        ),
    )

    iq_storage = IQStorage(
        base_dir=config["storage"]["raw_dir"],
        max_storage_bytes=limits.get("raw_max_bytes", 70 * 1024**3),
        min_free_bytes=limits.get("raw_min_free_bytes", 15 * 1024**3),
        volume=recording_volume,
    )

    segment_manager = CaptureSegmentManager()

    audio_enabled = sdr.get("audio_review_enabled") is True
    decoder_registry = build_decoder_registry(
        config, tracker, scratch_volume,
    )

    frequency_tracker = FrequencyTracker(tracker)
    if source_factory:
        logging.info("Live selection 130-150 and 430-440 MHz, %d S/s", source_factory.keywords["sample_rate_hz"])
    planner = RuntimePlanner(
        bandwidth_hz=source_factory.keywords["sample_rate_hz"] if source_factory else 2_000_000,
        frequency_tracker=frequency_tracker,
        guard_hz=config["sdr"].get("rf_guard_hz", 0),
        estimate_doppler_bounds=True,
        decoder_registry=decoder_registry if source_factory is not None else None,
        live_backlog=outstanding if source_factory else None,
        visibility=None,  # Antenna visibility filtering disabled for all satellites.
        science_first=config["sdr"].get("science_first", False) is True,
    )

    decoder_pipeline = DecoderPipeline(
        registry=decoder_registry,
        iq_storage=iq_storage,
    )

    from app.capture_segment_planner import continuous_capture_limit

    capture_limit = (
        continuous_capture_limit(
            source_factory.keywords["sample_rate_hz"]
        )
        if source_factory is not None
        else None
    )

    capture_pipeline = CapturePipeline(
        continuous_capture_limit_seconds=capture_limit,
        segment_manager=segment_manager,
        iq_storage=iq_storage,
        decoder_pipeline=decoder_pipeline,
        source_factory=source_factory,
    )

    parallel_workers = int(sdr.get("parallel_decode_workers", 1))

    if not 1 <= parallel_workers <= 3:
        raise ValueError("parallel_decode_workers must be between 1 and 3")

    available_cpus = (
        sorted(os.sched_getaffinity(0))
        if hasattr(os, "sched_getaffinity") else []
    )

    if source_factory and parallel_workers > 1 and len(available_cpus) >= 4:
        # Reserve the first available CPU for capture and scheduling.
        # Spawned decoder processes expand their affinity independently.
        os.sched_setaffinity(0, {available_cpus[0]})

        for variable in (
            "OMP_NUM_THREADS",
            "OPENBLAS_NUM_THREADS",
            "MKL_NUM_THREADS",
            "NUMEXPR_NUM_THREADS",
        ):
            os.environ[variable] = "1"

        logging.info(
            "Capture CPU affinity: %s",
            sorted(os.sched_getaffinity(0)),
        )

        decode_retry_executor = ParallelDecodeExecutor(
            config=config,
            config_path=CONFIG_PATH,
            cpu_ids=available_cpus[1:4],
            max_workers=parallel_workers,
            # Keep decoder disk and SQLite work out of a live LRPT pass.
            ready=lambda: bool(tracker.satellites) and not meteor_capture_guard(),
            cleanup=partial(
                reclaim, iq_storage.base_dir, review=True,
                min_free_bytes=iq_storage.min_free_bytes,
            ),
            recover_dispatches=capture_pipeline.recover_pending_decode_dispatches,
            catalog_signature=lambda norad_id: orbital_snapshot(
                tracker.satellites.get(norad_id)
            ),
            science_first=sdr.get("science_first", False) is True,
        )

        logging.info(
            "Parallel decode enabled: workers=%s cpus=%s",
            parallel_workers, available_cpus[1:4],
        )
    else:
        decode_retry_executor = DecodeRetryExecutor(
            decoder_pipeline=decoder_pipeline,
            batch_size=20,
            ready=(lambda: bool(tracker.satellites) and not meteor_capture_guard()) if source_factory else None,
            live_priority=source_factory is not None,
            science_first=config["sdr"].get("science_first", False) is True,
            cleanup=partial(reclaim, iq_storage.base_dir, review=True,
                            min_free_bytes=iq_storage.min_free_bytes) if source_factory else None,
            recover_dispatches=capture_pipeline.recover_pending_decode_dispatches,
        )

    if source_factory is not None and not audio_enabled:
        logging.info("Audio review disabled, skipped %d queued jobs", skip_live_audio_reviews())

    decode_retry_worker = DecodeRetryWorker(
        executor=decode_retry_executor,
        interval_seconds=1 if source_factory is not None else 10,
    )

    recovered_recordings = capture_pipeline.recover_interrupted_recordings()
    logging.info("Interrupted IQ recordings linked: %s", recovered_recordings)
    recovered_sessions = recover_interrupted_capture_sessions()

    logging.info(
        "Interrupted capture recovery completed: %s session(s) recovered",
        recovered_sessions,
    )

    executor = CaptureExecutor(
        continuous_capture_limit_seconds=capture_limit,
        planner=planner,
        dry_run=source_factory is None,
        segment_manager=segment_manager,
        iq_storage=iq_storage,
        pipeline=capture_pipeline,
    )

    logging.info("Ground Station components initialized")
    logging.info("Operating mode: %s", "DRY RUN" if source_factory is None else "LIVE RTL-SDR Blog V4L")

    try:
        run_service_loops(tracker, scheduler, executor, decode_retry_worker,
                          raw_dir=iq_storage.base_dir)
    finally:
        if isinstance(decode_retry_executor, ParallelDecodeExecutor):
            decode_retry_executor.close()

    logging.info("Ground Station stopped cleanly")


def run_maintenance_loop(tracker, scheduler, stop_event, raw_dir=None):
    now = time.monotonic()
    next_catalog = next_pass = next_schedule = next_retention = now
    next_space = now if raw_dir is not None else float('inf')
    tracker_ready = False

    while not stop_event.is_set():
        # A catalog or schedule rebuild can monopolize the Pi while a
        # continuous LRPT recording needs uninterrupted USB and disk I/O.
        if tracker_ready and meteor_capture_guard():
            stop_event.wait(10)
            continue
        now = time.monotonic()
        if now >= next_catalog:
            success = run_task(
                "Satellite catalog update",
                lambda: tracker.update(force=False, stop_event=stop_event),
            )
            now = time.monotonic()
            next_catalog = now + (CATALOG_INTERVAL if success else 300)
            if success:
                tracker_ready = True
                next_pass = now

        if not stop_event.is_set() and tracker_ready and time.monotonic() >= next_pass:
            success = run_task(
                "Satellite pass prediction",
                lambda: tracker.find_passes(hours=24, minimum_elevation=10, stop_event=stop_event),
            )
            now = time.monotonic()
            next_pass = now + (PASS_INTERVAL if success else 300)
            if success:
                next_schedule = now

        if not stop_event.is_set() and time.monotonic() >= next_schedule:
            run_task("Listening schedule generation", scheduler.generate_schedule)
            next_schedule = time.monotonic() + SCHEDULE_INTERVAL

        if not stop_event.is_set() and time.monotonic() >= next_retention:
            success = run_task(
                "Retention cleanup",
                lambda: run_retention_report(delete=True),
            )
            next_retention = time.monotonic() + (RETENTION_INTERVAL if success else 300)

        if not stop_event.is_set() and raw_dir is not None and time.monotonic() >= next_space:
            try:
                if shutil.disk_usage(raw_dir).free < 30*1024**3:
                    run_task('Low-space IQ cleanup', lambda: reclaim_low_space(raw_dir))
            except OSError:
                logging.exception('Unable to check IQ free space')
            next_space = time.monotonic() + SPACE_CHECK_INTERVAL

        next_due = min(
            next_catalog,
            next_pass if tracker_ready else next_catalog,
            next_schedule,
            next_retention,
            next_space,
        )
        stop_event.wait(max(0, next_due - time.monotonic()))


def run_service_loops(tracker, scheduler, executor, decode_retry_worker, raw_dir=None):
    maintenance_stop = threading.Event()
    maintenance_thread = threading.Thread(
        target=run_maintenance_loop,
        args=(tracker, scheduler, maintenance_stop, raw_dir),
        name="station-maintenance",
        daemon=False,
    )

    try:
        if not running:
            return

        decode_retry_worker.start()
        maintenance_thread.start()
        next_capture = time.monotonic()
        next_timing_report = next_capture + 60
        checks = failures = 0
        max_delay = max_runtime = 0.0

        while running:
            now = time.monotonic()
            if now < next_capture:
                time.sleep(min(1.0, next_capture - now))
                continue

            delay_seconds = now - next_capture
            max_delay = max(max_delay, delay_seconds)
            checks += 1
            logging.debug("Capture check schedule delay: %.3fs", delay_seconds)
            try:
                result = executor.execute_once()
                if result["status"] not in ("idle", "waiting"):
                    logging.info(
                        "Capture executor: status=%s session=%s",
                        result["status"],
                        result.get("session_key"),
                    )
            except Exception:
                failures += 1
                logging.exception("Capture executor check failed")

            completed = time.monotonic()
            # A synchronous recording occupies the scheduler. Its duration
            # belongs in runtime, not in the next wake-up delay.
            next_capture = max(now + CAPTURE_INTERVAL, completed)
            max_runtime = max(max_runtime, completed - now)
            if completed >= next_timing_report:
                logging.info(
                    "Capture timing checks=%d failures=%d max_delay_ms=%.1f max_runtime_ms=%.1f",
                    checks, failures, max_delay * 1000, max_runtime * 1000,
                )
                next_timing_report = completed + 60
                checks = failures = 0
                max_delay = max_runtime = 0.0

    finally:
        maintenance_stop.set()
        try:
            if not decode_retry_worker.stop(timeout=WORKER_SHUTDOWN_GRACE_SECONDS):
                logging.warning("Still waiting for the active decode operation to stop")
                decode_retry_worker.stop()
        finally:
            if maintenance_thread.ident is not None:
                maintenance_thread.join(timeout=WORKER_SHUTDOWN_GRACE_SECONDS)
                if maintenance_thread.is_alive():
                    logging.warning("Still waiting for the active maintenance operation to stop")
                    maintenance_thread.join()


if __name__ == "__main__":
    try:
        start_ground_station()
    except Exception:
        logging.exception("Ground Station startup failed")
        raise
