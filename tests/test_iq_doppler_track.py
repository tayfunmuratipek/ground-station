import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from skyfield.api import EarthSatellite, load, wgs84

from app.iq_channelizer import DopplerTrack
from app.iq_doppler_track import build_recording_doppler_track, load_recording_orbit
from app.iq_storage import IQStorage
from app.satellite_tracker import SatelliteTracker


class TestIQDopplerTrack(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.started_at = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        self.center_hz = 145_800_000
        self.storage = IQStorage(base_dir=self.root / "raw", min_free_bytes=0)
        self.orbit = {
            "OBJECT_NAME": "Test ISS", "OBJECT_ID": "1998-067A",
            "EPOCH": "2026-12-02T12:00:00.000000",
            "MEAN_MOTION": 15.5, "ECCENTRICITY": 0.0005,
            "INCLINATION": 51.64, "RA_OF_ASC_NODE": 120,
            "ARG_OF_PERICENTER": 45, "MEAN_ANOMALY": 315,
            "EPHEMERIS_TYPE": 0, "CLASSIFICATION_TYPE": "U", "NORAD_CAT_ID": 25544,
            "ELEMENT_SET_NO": 999, "REV_AT_EPOCH": 12345, "BSTAR": 0.00018,
            "MEAN_MOTION_DOT": 0.0001, "MEAN_MOTION_DDOT": 0,
        }
        self.orbit_path = self.root / "orbit.csv"
        self.station_path = self.root / "station.json"
        self.location = {"latitude": 28.1, "longitude": -15.4, "elevation_m": 300}
        self.station_path.write_text(json.dumps({"location": self.location}), encoding="utf-8")

    def write_orbits(self, *rows):
        with self.orbit_path.open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=self.orbit.keys())
            writer.writeheader()
            writer.writerows(rows)

    def test_builds_track_from_recording_clock_through_end(self):
        self.write_orbits(
            {**self.orbit, "EPOCH": "2026-12-02T10:00:00.000000"},
            {**self.orbit, "EPOCH": "2026-12-02T13:00:00+01:00"},
        )
        recording = self.storage.write_recording(
            bytes(2 * 1_300),
            {
                "norad_id": 999999, "satellite_name": "Wideband",
                "center_frequency_hz": self.center_hz, "sample_rate_hz": 100,
                "sample_format": "ci8_interleaved", "device_name": "Simulated",
            },
            started_at=self.started_at,
        )

        track, orbit_epoch = build_recording_doppler_track(
            self.storage, recording["iq_file_path"], orbit_csv=self.orbit_path,
            station_config=self.station_path, norad_id=25544, frequency_hz=self.center_hz,
        )
        self.assertEqual(orbit_epoch, self.started_at)
        self.assertEqual([point[0] for point in track], [0, 5, 10, 13])
        DopplerTrack(track).require_coverage(12.99)

        tracker = SatelliteTracker.__new__(SatelliteTracker)
        tracker.timescale = load.timescale(builtin=True)
        tracker.observer = wgs84.latlon(
            self.location["latitude"], self.location["longitude"], self.location["elevation_m"],
        )
        tracker.satellites = {25544: EarthSatellite.from_omm(tracker.timescale, self.orbit)}
        for seconds, shift in track:
            expected = tracker.get_doppler(
                25544, self.center_hz, self.started_at + timedelta(seconds=seconds),
            )["doppler_shift_hz"]
            self.assertAlmostEqual(shift, expected, places=6)
        self.assertNotEqual(track[0][1], track[-1][1])

    def test_skips_invalid_nearest_epoch_and_uses_matching_norad(self):
        self.write_orbits(
            {**self.orbit, "MEAN_MOTION": "invalid"},
            {**self.orbit, "NORAD_CAT_ID": 99999},
            {**self.orbit, "EPOCH": "2026-12-02T11:00:00.000000Z"},
        )
        timescale = load.timescale(builtin=True)
        satellite, epoch = load_recording_orbit(
            self.orbit_path, 25544, self.started_at, timescale,
        )
        self.assertEqual(satellite.model.satnum, 25544)
        self.assertEqual(epoch, self.started_at - timedelta(hours=1))
        with self.assertRaisesRegex(ValueError, "No usable OMM record found"):
            load_recording_orbit(self.orbit_path, 12345, self.started_at, timescale)
