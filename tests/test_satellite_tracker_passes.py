import unittest

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from app.satellite_tracker import SatelliteTracker


class FakeSkyfieldTime:

    def __init__(self, value):
        self.value = value

    def utc_datetime(self):
        return self.value


class TestSatelliteTrackerPasses(unittest.TestCase):

    def test_descending_pass_at_search_start_is_recorded(self):
        tracker = SatelliteTracker.__new__(SatelliteTracker)
        tracker.observer = object()
        tracker.pass_candidate_ids = {12345}
        tracker.source_membership = {12345: {"amateur"}}

        sample_times = object()
        tracker.timescale = Mock()
        tracker.timescale.from_datetime.side_effect = lambda value: value
        tracker.timescale.from_datetimes.return_value = sample_times

        satellite = MagicMock()
        satellite.name = "DESCENDING SATELLITE"

        now = datetime.now(timezone.utc)
        peak_datetime = now - timedelta(minutes=5)
        set_datetime = now + timedelta(minutes=10)

        peak_time = FakeSkyfieldTime(peak_datetime)
        set_time = FakeSkyfieldTime(set_datetime)

        satellite.find_events.return_value = (
            [peak_time, set_time],
            [1, 2],
        )

        sample_topocentric = Mock()
        sample_topocentric.altaz.return_value = (
            SimpleNamespace(degrees=[25.0, 20.0]),
            None,
            None,
        )

        peak_topocentric = Mock()
        peak_topocentric.altaz.return_value = (
            SimpleNamespace(degrees=45.2),
            None,
            None,
        )

        position = Mock()
        position.at.side_effect = (
            lambda value:
                sample_topocentric
                if value is sample_times
                else peak_topocentric
        )

        satellite.__sub__.return_value = position
        tracker.satellites = {12345: satellite}

        with patch(
            "app.satellite_tracker.save_satellite_passes"
        ):
            passes = tracker.find_passes(
                hours=1,
                minimum_elevation=10,
                sample_minutes=5,
            )

        self.assertEqual(len(passes), 1)
        self.assertEqual(
            passes[0]["max_elevation_deg"],
            45.2,
        )
        self.assertEqual(
            passes[0]["set"],
            set_datetime.isoformat(),
        )

    def test_pass_already_active_at_search_start_is_recorded(self):
        tracker = SatelliteTracker.__new__(SatelliteTracker)

        tracker.observer = object()
        tracker.pass_candidate_ids = {12345}
        tracker.source_membership = {
            12345: {"amateur", "stations"}
        }

        sample_times = object()

        tracker.timescale = Mock()
        tracker.timescale.from_datetime.side_effect = (
            lambda value: value
        )
        tracker.timescale.from_datetimes.return_value = sample_times

        satellite = MagicMock()
        satellite.name = "TEST SATELLITE"

        peak_datetime = (
            datetime.now(timezone.utc)
            + timedelta(minutes=10)
        )
        set_datetime = (
            datetime.now(timezone.utc)
            + timedelta(minutes=20)
        )

        peak_time = FakeSkyfieldTime(peak_datetime)
        set_time = FakeSkyfieldTime(set_datetime)

        satellite.find_events.return_value = (
            [peak_time, set_time],
            [1, 2],
        )

        sample_topocentric = Mock()
        sample_topocentric.altaz.return_value = (
            SimpleNamespace(degrees=[25.0, 30.0]),
            None,
            None,
        )

        peak_topocentric = Mock()
        peak_topocentric.altaz.return_value = (
            SimpleNamespace(degrees=45.2),
            None,
            None,
        )

        position = Mock()
        position.at.side_effect = (
            lambda value:
                sample_topocentric
                if value is sample_times
                else peak_topocentric
        )

        satellite.__sub__.return_value = position

        tracker.satellites = {
            12345: satellite
        }

        before_search = datetime.now(timezone.utc)

        with patch(
            "app.satellite_tracker.save_satellite_passes"
        ) as save_passes:

            passes = tracker.find_passes(
                hours=1,
                minimum_elevation=10,
                sample_minutes=5,
            )

        after_search = datetime.now(timezone.utc)

        self.assertEqual(len(passes), 1)

        recorded_pass = passes[0]

        self.assertEqual(
            recorded_pass["satellite"],
            "TEST SATELLITE",
        )

        self.assertEqual(
            recorded_pass["norad_id"],
            12345,
        )

        self.assertEqual(
            recorded_pass["sources"],
            ["amateur", "stations"],
        )

        rise_datetime = datetime.fromisoformat(
            recorded_pass["rise"]
        )

        self.assertGreaterEqual(
            rise_datetime,
            before_search,
        )

        self.assertLessEqual(
            rise_datetime,
            after_search,
        )

        self.assertEqual(
            recorded_pass["set"],
            set_datetime.isoformat(),
        )

        self.assertEqual(
            recorded_pass["max_elevation_deg"],
            45.2,
        )

        save_passes.assert_called_once_with(passes)


if __name__ == "__main__":
    unittest.main()
