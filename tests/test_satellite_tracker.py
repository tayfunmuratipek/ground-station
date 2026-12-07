
import csv
import json
import os
import tempfile
import time
import unittest

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from app.satellite_tracker import SatelliteTracker


class TestSatelliteTrackerOrbitalCache(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self.temp_dir.name)

        self.tracker = SatelliteTracker.__new__(SatelliteTracker)
        self.tracker.cache_dir = self.cache_dir
        self.tracker.session = Mock()

        self.cache_path = self.cache_dir / "satnogs_orbital.json"

    def tearDown(self):
        self.temp_dir.cleanup()

    def make_cache_stale(self):
        old_time = time.time() - (25 * 3600)
        os.utime(self.cache_path, (old_time, old_time))

    def mock_response(self, payload):
        response = Mock()
        response.json.return_value = payload
        response.raise_for_status.return_value = None
        return response

    def test_empty_api_response_preserves_previous_cache(self):
        original_content = json.dumps([
            {"norad_cat_id": 25544}
        ])

        self.cache_path.write_text(original_content, encoding="utf-8")
        self.make_cache_stale()

        self.tracker.session.get.return_value = self.mock_response([])

        self.tracker._load_satnogs_orbital(set())

        self.tracker.session.get.assert_called_once()

        self.assertEqual(
            self.cache_path.read_text(encoding="utf-8"),
            original_content,
        )

    def test_invalid_json_preserves_previous_cache(self):
        original_content = json.dumps([
            {"norad_cat_id": 25544}
        ])

        self.cache_path.write_text(original_content, encoding="utf-8")
        self.make_cache_stale()

        response = Mock()
        response.raise_for_status.return_value = None
        response.json.side_effect = json.JSONDecodeError(
            "Invalid JSON", "invalid", 0
        )

        self.tracker.session.get.return_value = response

        result, statistics = self.tracker._load_satnogs_orbital(set())

        self.tracker.session.get.assert_called_once()

        self.assertEqual(result, {})
        self.assertEqual(
            statistics,
            {"loaded": 0, "stale": 0, "invalid": 0},
        )
        self.assertEqual(
            self.cache_path.read_text(encoding="utf-8"),
            original_content,
        )

    def test_valid_api_response_updates_cache(self):
        records = [
            {"norad_cat_id": 25544}
        ]

        self.tracker.session.get.return_value = self.mock_response(records)

        self.tracker._load_satnogs_orbital(set())

        self.tracker.session.get.assert_called_once()

        cached_records = json.loads(
            self.cache_path.read_text(encoding="utf-8")
        )

        self.assertEqual(cached_records, records)

class TestSatelliteTrackerEpochSelection(unittest.TestCase):

    def setUp(self):
        cache_dir = tempfile.TemporaryDirectory()
        self.addCleanup(cache_dir.cleanup)
        self.tracker = SatelliteTracker.__new__(SatelliteTracker)
        self.tracker.cache_dir = Path(cache_dir.name)
        self.tracker.timescale = Mock()
        self.tracker.radio_catalog = Mock()
        self.tracker.radio_catalog.classify.return_value = {
            "candidate_ids": {25544}, "statistics": {},
        }

    def test_celestrak_uses_newest_valid_epoch_across_sources(self):
        self.tracker.SOURCES = ("active", "stations", "visual")
        for source, rows in {
            "active": [
                (25544, "2026-11-01T10:00:00", "old"),
                (25544, "2026-11-01T17:00:00", "invalid"),
            ],
            "stations": [(25544, "2026-11-01T14:00:00+02:00", "new")],
            "visual": [(25544, "2026-11-01T11:00:00Z", "older")],
        }.items():
            with self.tracker._cache_path(source).open("w", newline="") as file:
                writer = csv.writer(file)
                writer.writerow(("NORAD_CAT_ID", "EPOCH", "OBJECT_NAME"))
                writer.writerows(rows)

        def from_omm(timescale, row):
            if row["OBJECT_NAME"] == "invalid":
                raise ValueError("Invalid orbital elements")
            return dict(row)

        self.tracker._load_satnogs_orbital = Mock(return_value=({}, {"loaded": 0}))
        with patch("app.satellite_tracker.EarthSatellite.from_omm", side_effect=from_omm):
            self.tracker.load_satellites()

        selected = self.tracker.satellites[25544]
        self.assertEqual(selected["OBJECT_NAME"], "new")
        self.assertEqual(selected["EPOCH"], "2026-11-01T12:00:00.000000")
        self.assertEqual(self.tracker.source_membership[25544], set(self.tracker.SOURCES))

    def test_satnogs_uses_newest_utc_epoch_even_when_older_record_is_last(self):
        now = datetime.now(timezone.utc)
        newest = now - timedelta(days=1)
        older = now - timedelta(days=2)
        offset = timezone(timedelta(hours=2))
        records = [
            {"norad_cat_id": 25544, "epoch": newest.astimezone(offset).isoformat()},
            {"norad_cat_id": 25544, "epoch": older.isoformat()},
        ]
        cache = self.tracker.cache_dir / "satnogs_orbital.json"
        cache.write_text(json.dumps(records), encoding="utf-8")

        with patch("app.satellite_tracker.EarthSatellite.from_omm",
                   side_effect=lambda timescale, row: dict(row)):
            satellites, statistics = self.tracker._load_satnogs_orbital({25544})

        self.assertEqual(satellites[25544]["EPOCH"], newest.strftime("%Y-%m-%dT%H:%M:%S.%f"))
        self.assertEqual(statistics, {"loaded": 1, "stale": 0, "invalid": 0})


class TestSatelliteTrackerUpdate(unittest.TestCase):

    def setUp(self):
        self.tracker = SatelliteTracker.__new__(SatelliteTracker)
        self.tracker.download_catalogs = Mock(
            return_value={"source": "downloaded"}
        )

    def test_update_raises_when_no_orbital_data_loaded(self):
        self.tracker.load_satellites = Mock(
            return_value={
                "total_unique": 0,
                "pass_candidates": 0,
            }
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "no usable orbital data",
        ):
            self.tracker.update()

    def test_update_succeeds_when_orbital_data_is_loaded(self):
        loaded = {
            "total_unique": 10,
            "pass_candidates": 0,
        }
        self.tracker.load_satellites = Mock(return_value=loaded)

        result = self.tracker.update()

        self.assertEqual(result["loaded"], loaded)
        self.assertEqual(
            result["downloads"],
            {"source": "downloaded"},
        )

if __name__ == "__main__":
    unittest.main()
