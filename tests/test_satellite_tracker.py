
import csv
import json
import os
import tempfile
import threading
import time
import unittest

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from app.satellite_tracker import SatelliteTracker
from skyfield.api import load


class TestCelesTrakCatalogDownload(unittest.TestCase):

    # OMM columns and sample record consumed by the tracker.
    header = (
        "OBJECT_NAME,OBJECT_ID,EPOCH,MEAN_MOTION,ECCENTRICITY,INCLINATION,"
        "RA_OF_ASC_NODE,ARG_OF_PERICENTER,MEAN_ANOMALY,EPHEMERIS_TYPE,"
        "CLASSIFICATION_TYPE,NORAD_CAT_ID,ELEMENT_SET_NO,REV_AT_EPOCH,BSTAR,"
        "MEAN_MOTION_DOT,MEAN_MOTION_DDOT"
    )
    row = (
        "ISS,1998-067A,2026-11-01T10:00:00.000000,15.5,0.001,51.6,20,30,40,"
        "0,U,25544,999,1,0.0001,0.00001,0"
    )

    def setUp(self):
        cache_dir = tempfile.TemporaryDirectory()
        self.addCleanup(cache_dir.cleanup)
        self.tracker = SatelliteTracker.__new__(SatelliteTracker)
        self.tracker.cache_dir = Path(cache_dir.name)
        self.tracker.session = Mock()
        self.cache = self.tracker._cache_path("active")

    def download(self, content, status_code=200):
        self.tracker.session.get.return_value = Mock(
            text=content, status_code=status_code, headers={}, links={},
        )
        return self.tracker._download_source("active", "GROUP", "active", force=True)

    def test_invalid_second_row_preserves_previous_snapshot(self):
        previous = f"{self.header}\n{self.row}\n"
        self.cache.write_text(previous, encoding="utf-8")

        for bad_row in (
            "Second,2020-001A,2026-11-01T10:00:00",
            self.row.replace(",15.5,", ",nan,"),
            self.row.replace(",25544,", ",invalid,"),
            self.row.replace("2026-11-01T10:00:00.000000", "invalid"),
        ):
            with self.subTest(bad_row=bad_row):
                self.assertEqual(self.download(f"{previous}{bad_row}\n"), "stale")
                self.assertEqual(self.cache.read_text(encoding="utf-8"), previous)

    def test_missing_omm_columns_without_cache_is_rejected(self):
        self.assertEqual(self.download("NORAD_CAT_ID\n25544\n"), "failed")
        self.assertFalse(self.cache.exists())

    def test_partial_http_response_preserves_previous_snapshot(self):
        previous = f"{self.header}\n{self.row}\n"
        self.cache.write_text(previous, encoding="utf-8")
        self.assertEqual(self.download(previous, status_code=206), "stale")
        self.assertEqual(self.cache.read_text(encoding="utf-8"), previous)

    def test_repeated_valid_snapshot_confirms_catalog_removal(self):
        complete = f"{self.header}\n{self.row}\n"
        previous = complete + self.row.replace(",25544,", ",25545,") + "\n"
        self.cache.write_text(previous, encoding="utf-8")

        self.assertEqual(self.download(complete), "stale")
        self.assertEqual(self.cache.read_text(encoding="utf-8"), previous)

        # Confirmation survives a tracker restart and changes in orbital values.
        restarted = SatelliteTracker.__new__(SatelliteTracker)
        restarted.cache_dir = self.tracker.cache_dir
        restarted.session = self.tracker.session
        self.tracker = restarted
        refreshed = complete.replace(",15.5,", ",15.6,")
        self.assertEqual(self.download(refreshed), "downloaded")
        self.assertEqual(self.cache.read_text(encoding="utf-8"), refreshed)

    def test_complete_response_clears_an_unconfirmed_removal(self):
        partial = f"{self.header}\n{self.row}\n"
        complete = partial + self.row.replace(",25544,", ",25545,") + "\n"
        self.cache.write_text(complete, encoding="utf-8")

        self.assertEqual(self.download(partial), "stale")
        self.assertEqual(self.download(complete), "downloaded")
        self.assertEqual(self.download(partial), "stale")
        self.assertEqual(self.cache.read_text(encoding="utf-8"), complete)

    def test_equal_record_count_does_not_hide_unconfirmed_removal(self):
        first = f"{self.header}\n{self.row}\n"
        previous = first + self.row.replace(",25544,", ",25545,") + "\n"
        self.cache.write_text(previous, encoding="utf-8")
        replacement = first + self.row.replace(",25544,", ",25546,") + "\n"

        self.assertEqual(self.download(replacement), "stale")
        self.assertEqual(self.cache.read_text(encoding="utf-8"), previous)


class TestSatelliteTrackerOrbitalCache(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self.temp_dir.name)

        self.tracker = SatelliteTracker.__new__(SatelliteTracker)
        self.tracker.cache_dir = self.cache_dir
        self.tracker.session = Mock()
        self.tracker.timescale = load.timescale(builtin=True)

        self.cache_path = self.cache_dir / "satnogs_orbital.json"

    def tearDown(self):
        self.temp_dir.cleanup()

    def make_cache_stale(self):
        old_time = time.time() - (25 * 3600)
        os.utime(self.cache_path, (old_time, old_time))

    def mock_response(self, payload):
        return Mock(status_code=200, headers={}, links={}, text=json.dumps(payload))

    @staticmethod
    def orbit(norad_id=25544, days=1):
        template = TestCelesTrakCatalogDownload
        record = {key.lower(): value for key, value in
                  zip(template.header.split(","), template.row.split(","))}
        record["norad_cat_id"] = norad_id
        record["epoch"] = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        return record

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

        response = Mock(status_code=200, headers={}, links={}, text="invalid")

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
        records = [self.orbit()]

        self.tracker.session.get.return_value = self.mock_response(records)

        self.tracker._load_satnogs_orbital(set())

        self.tracker.session.get.assert_called_once()

        cached_records = json.loads(
            self.cache_path.read_text(encoding="utf-8")
        )

        self.assertEqual(cached_records, records)

    def test_malformed_download_does_not_replace_valid_orbital_cache(self):
        previous = json.dumps([self.orbit()])
        self.cache_path.write_text(previous)
        self.make_cache_stale()
        self.tracker.session.get.return_value = self.mock_response([self.orbit(25545), None])
        satellites, statistics = self.tracker._load_satnogs_orbital({25544, 25545})
        self.assertEqual(set(satellites), {25544})
        self.assertEqual(statistics["loaded"], 1)
        self.assertEqual(self.cache_path.read_text(), previous)

    def test_equivalent_orbital_rows_across_pages_count_as_raw_rows(self):
        record = self.orbit()
        duplicate = {**record, "updated_on": "different", "source_uri": "alternate"}
        self.tracker.session.get.side_effect = [
            self.mock_response({"count": 2, "next": "?page=2", "results": [record]}),
            self.mock_response({"count": 2, "next": None, "results": [duplicate]}),
        ]
        satellites, _ = self.tracker._load_satnogs_orbital({25544})
        self.assertEqual(set(satellites), {25544})
        self.assertEqual(json.loads(self.cache_path.read_text()), [record])

    def test_conflicting_orbital_duplicate_preserves_previous_cache(self):
        previous = json.dumps([self.orbit(days=2)])
        self.cache_path.write_text(previous)
        self.make_cache_stale()
        record = self.orbit()
        conflicting = {**record, "mean_motion": "15.6"}
        self.tracker.session.get.return_value = self.mock_response([record, conflicting])
        with self.assertLogs("app.satellite_tracker", level="ERROR") as logs:
            satellites, _ = self.tracker._load_satnogs_orbital({25544})
        self.assertEqual(set(satellites), {25544})
        self.assertIn("Conflicting SatNOGS records", "\n".join(logs.output))
        self.assertEqual(self.cache_path.read_text(), previous)

    def test_partial_orbital_snapshot_preserves_missing_and_newer_elements(self):
        retained = self.orbit()
        missing = self.orbit(25545)
        new = self.orbit(25546)
        self.cache_path.write_text(json.dumps([retained, missing]))
        self.make_cache_stale()
        self.tracker.session.get.return_value = self.mock_response([self.orbit(days=2), new])
        satellites, _ = self.tracker._load_satnogs_orbital({25544, 25545, 25546})
        self.assertEqual(set(satellites), {25544, 25545, 25546})
        self.assertEqual(json.loads(self.cache_path.read_text()), [retained, missing, new])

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

    def test_shutdown_skips_remaining_catalogs_and_loading(self):
        del self.tracker.download_catalogs
        stop_event = threading.Event()
        self.tracker.SOURCES = {"first": ("GROUP", "first"), "later": ("GROUP", "later")}

        def download(*args, **kwargs):
            stop_event.set()
            return "downloaded"

        self.tracker._download_source = Mock(side_effect=download)
        self.tracker.load_satellites = Mock()
        self.assertIsNone(self.tracker.update(stop_event=stop_event))
        self.tracker._download_source.assert_called_once_with(
            "first", "GROUP", "first", force=False,
        )
        self.tracker.load_satellites.assert_not_called()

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
