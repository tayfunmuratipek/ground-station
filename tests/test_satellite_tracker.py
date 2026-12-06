
import json
import os
import tempfile
import time
import unittest

from pathlib import Path
from unittest.mock import Mock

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
