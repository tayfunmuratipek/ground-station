"""Independent decoder process entry point."""

import os
import logging
from pathlib import Path

_pipeline = None
_tracker = None
_catalog_signature = None


def initialize_decoder_process(config, config_path, cpu_ids):
    global _pipeline, _tracker, _catalog_signature

    if hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, set(cpu_ids))

        if os.sched_getaffinity(0) != set(cpu_ids):
            raise RuntimeError("Decoder CPU affinity mismatch")

    os.nice(5)

    for name in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        os.environ[name] = "1"

    from app.database import configure_database
    from app.satellite_tracker import SatelliteTracker
    from app.storage_volume import StorageVolume
    from app.iq_storage import IQStorage
    from app.decoder_pipeline import DecoderPipeline
    from app.decoder_factory import build_decoder_registry

    storage = config["storage"]
    limits = config.get("storage_limits", {})

    configure_database(
        Path(storage["database_dir"]) / "groundstation.db",
        max_bytes=limits.get("database_max_bytes"),
    )

    raw_volume = StorageVolume(
        limits.get("raw_mount"),
        limits.get("raw_uuid"),
    )

    scratch_volume = StorageVolume(
        limits.get("scratch_mount"),
        limits.get("scratch_uuid"),
    )

    _tracker = SatelliteTracker(
        config_path=str(config_path),
        cache_dir=storage.get("satellites_dir")
        or storage.get("satellites")
        or "/var/lib/ground-station/satellites",
    )

    iq_storage = IQStorage(
        base_dir=storage["raw_dir"],
        max_storage_bytes=limits.get(
            "raw_max_bytes", 70 * 1024**3
        ),
        min_free_bytes=limits.get(
            "raw_min_free_bytes", 15 * 1024**3
        ),
        volume=raw_volume,
    )

    _pipeline = DecoderPipeline(
        registry=build_decoder_registry(
            config, _tracker, scratch_volume
        ),
        iq_storage=iq_storage,
    )

    _catalog_signature = None

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    logging.info(
        "Independent decoder process initialized: pid=%s cpus=%s",
        os.getpid(), cpu_ids,
    )


def orbital_snapshot(satellite):
    if satellite is None:
        return None

    model = satellite.model

    return (
        satellite.name,
        model.satnum,
        model.jdsatepoch - 2433281.5 + model.jdsatepochF,
        model.bstar,
        model.ndot,
        model.nddot,
        model.ecco,
        model.argpo,
        model.inclo,
        model.mo,
        model.no_kozai,
        model.nodeo,
    )


def restore_satellite(snapshot, timescale):
    from sgp4.api import Satrec, WGS72
    from skyfield.api import EarthSatellite

    name, norad_id, epoch, *elements = snapshot

    model = Satrec()
    model.sgp4init(
        WGS72, "i", norad_id, epoch, *elements
    )

    satellite = EarthSatellite.from_satrec(
        model, timescale
    )
    satellite.name = name

    return satellite


def execute_decode_job(job_id, catalog_snapshot):
    if _pipeline is None:
        raise RuntimeError("Decoder process not initialized")

    _tracker.satellites = {}

    if catalog_snapshot is not None:
        satellite = restore_satellite(
            catalog_snapshot, _tracker.timescale
        )
        _tracker.satellites[satellite.model.satnum] = satellite

    return _pipeline.retry_decode_job(job_id)
