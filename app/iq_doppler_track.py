"""Generate an offline Doppler track from recorded IQ and local CelesTrak OMM data."""

import argparse
import csv
from datetime import timedelta
import json
import math
from pathlib import Path
import sys

from skyfield.api import EarthSatellite, load, wgs84

from app.doppler import calculate_doppler_from_state
from app.iq_storage import IQStorage
from app.satellite_tracker import SatelliteTracker


def load_recording_orbit(orbit_csv, norad_id, reference_time, timescale):
    """Select the closest usable element epoch to the recording midpoint."""
    candidates = []
    with Path(orbit_csv).open(encoding="utf-8-sig", newline="") as source:
        for record in csv.DictReader(source):
            try:
                if int(record["NORAD_CAT_ID"]) == norad_id:
                    epoch = SatelliteTracker._parse_omm_epoch(record["EPOCH"])
                    candidates.append((epoch, record))
            except (KeyError, TypeError, ValueError):
                continue

    for epoch, record in sorted(candidates, key=lambda item: abs(item[0] - reference_time)):
        record["EPOCH"] = epoch.strftime("%Y-%m-%dT%H:%M:%S.%f")
        try:
            return EarthSatellite.from_omm(timescale, record), epoch
        except (KeyError, TypeError, ValueError, OverflowError):
            continue

    raise ValueError(f"No usable OMM record found for NORAD {norad_id}")


def build_recording_doppler_track(
    storage, iq_path, *, orbit_csv, station_config, norad_id, frequency_hz, step_seconds=5,
):
    """Return [seconds, observed-minus-nominal Hz] through the end of the IQ data."""
    recording = storage.read_recording(iq_path)
    metadata = recording["metadata"]
    if metadata["sample_format"] != "ci8_interleaved":
        raise ValueError("Doppler track generation requires ci8_interleaved IQ")

    step_seconds = float(step_seconds)
    if not math.isfinite(step_seconds) or step_seconds <= 0:
        raise ValueError("Doppler step must be finite and positive")

    started_at = IQStorage._utc_datetime(metadata["started_at"])
    duration = (recording["file_size_bytes"] // 2) / metadata["sample_rate_hz"]
    intervals = duration / step_seconds
    if intervals > 100_000:
        raise ValueError("Doppler track is too large; increase the sample interval")
    offsets = []
    for index in range(math.ceil(intervals)):
        offset = index * step_seconds
        if offset < duration:
            offsets.append(offset)
    offsets.append(duration)

    with Path(station_config).open(encoding="utf-8") as source:
        location = json.load(source)["location"]
    observer = wgs84.latlon(
        float(location["latitude"]), float(location["longitude"]),
        elevation_m=float(location["elevation_m"]),
    )
    timescale = load.timescale(builtin=True)
    satellite, orbit_epoch = load_recording_orbit(
        orbit_csv, int(norad_id), started_at + timedelta(seconds=duration / 2), timescale,
    )
    times = timescale.from_datetimes([
        started_at + timedelta(seconds=offset) for offset in offsets
    ])
    relative = (satellite - observer).at(times)
    if relative.message is not None and any(relative.message):
        raise ValueError(f"Unable to propagate NORAD {norad_id} over the recording")

    track = []
    for offset, position_km, velocity_km_s in zip(
        offsets, relative.position.km.T, relative.velocity.km_per_s.T,
    ):
        result = calculate_doppler_from_state(position_km * 1000, velocity_km_s * 1000, frequency_hz)
        track.append([offset, result["doppler_shift_hz"]])
    return track, orbit_epoch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iq_path", type=Path)
    parser.add_argument("--orbit-csv", type=Path, required=True, help="Local CelesTrak OMM CSV")
    parser.add_argument("--station-config", type=Path, required=True)
    parser.add_argument("--storage-dir", type=Path, default=Path("/var/lib/ground-station/raw"))
    parser.add_argument("--norad-id", type=int, required=True)
    parser.add_argument("--frequency-hz", type=float, required=True, help="Nominal carrier in Hz")
    parser.add_argument("--step-seconds", type=float, default=5)
    args = parser.parse_args()
    track, orbit_epoch = build_recording_doppler_track(
        IQStorage(base_dir=args.storage_dir), args.iq_path,
        orbit_csv=args.orbit_csv, station_config=args.station_config,
        norad_id=args.norad_id, frequency_hz=args.frequency_hz, step_seconds=args.step_seconds,
    )
    print(f"OMM epoch: {orbit_epoch.isoformat()}", file=sys.stderr)
    print(json.dumps(track))


if __name__ == "__main__":
    main()
