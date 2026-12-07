import threading
import unittest

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from skyfield.api import EarthSatellite, load, wgs84

from app.satellite_tracker import SatelliteTracker


class FakeSkyfieldTime:

    def __init__(self, value):
        self.value = value

    def utc_datetime(self):
        return self.value


class TestSatelliteTrackerPasses(unittest.TestCase):

    def test_narrow_pass_matches_unfiltered_skyfield_events(self):
        timescale = load.timescale(builtin=True)
        satellite = EarthSatellite(
            "1 25544U 98067A   26336.50000000  .00010000  00000+0  18000-3 0  9990",
            "2 25544  51.6400 120.0000 0005000  45.0000 315.0000 15.50000000123456",
            "TEST ISS",
            timescale,
        )
        peak = satellite.epoch.utc_datetime()
        start = peak - timedelta(seconds=150)
        end = start + timedelta(minutes=5)
        subpoint = wgs84.subpoint(satellite.at(satellite.epoch))
        observer = wgs84.latlon(subpoint.latitude.degrees, subpoint.longitude.degrees)
        threshold = 70
        coarse_times = timescale.from_datetimes([start, end])
        coarse_altitudes = (satellite - observer).at(coarse_times).altaz()[0].degrees
        self.assertLess(max(coarse_altitudes), threshold - 5)

        event_times, event_codes = satellite.find_events(
            observer,
            timescale.from_datetime(start - timedelta(hours=3)),
            timescale.from_datetime(end),
            altitude_degrees=threshold,
        )
        self.assertEqual(list(event_codes), [0, 1, 2])

        tracker = SatelliteTracker.__new__(SatelliteTracker)
        tracker.timescale = timescale
        tracker.observer = observer
        tracker.satellites = {25544: satellite}
        tracker.pass_candidate_ids = {25544}
        tracker.source_membership = {25544: {"stations"}}

        with (
            patch("app.satellite_tracker.datetime") as clock,
            patch("app.satellite_tracker.save_satellite_passes") as save_passes,
        ):
            clock.now.return_value = start
            passes = tracker.find_passes(
                hours=5 / 60, minimum_elevation=threshold, sample_minutes=5,
            )

        self.assertEqual(len(passes), 1)
        self.assertEqual(passes[0]["rise"], event_times[0].utc_datetime().isoformat())
        self.assertEqual(passes[0]["set"], event_times[2].utc_datetime().isoformat())
        self.assertGreater(passes[0]["max_elevation_deg"], 85)
        save_passes.assert_called_once_with(passes)

    def test_retains_highest_peak_and_closes_pass_beyond_search_window(self):
        start = datetime(2026, 12, 7, 18, tzinfo=timezone.utc)
        minutes = lambda value: FakeSkyfieldTime(start + timedelta(minutes=value))
        tracker = SatelliteTracker.__new__(SatelliteTracker)
        tracker.timescale = Mock()
        tracker.timescale.from_datetime.side_effect = FakeSkyfieldTime
        tracker.observer = object()
        tracker.pass_candidate_ids = {12345}
        tracker.source_membership = {12345: {"stations"}}
        satellite = MagicMock()
        satellite.name = "Two peaks"
        tracker.satellites = {12345: satellite}
        satellite.find_events.side_effect = [
            ([minutes(55), minutes(57), minutes(59)], [0, 1, 1]),
            ([minutes(65), minutes(75), minutes(80), minutes(85)], [2, 0, 1, 2]),
        ]
        satellite.__sub__.return_value.at.side_effect = [
            Mock(altaz=Mock(return_value=[SimpleNamespace(degrees=elevation)]))
            for elevation in [70, 30]
        ]

        with (
            patch("app.satellite_tracker.datetime") as clock,
            patch("app.satellite_tracker.save_satellite_passes") as save,
        ):
            clock.now.return_value = start
            passes = tracker.find_passes(hours=1)

        self.assertEqual(len(passes), 1)
        self.assertEqual(passes[0]["max_elevation_deg"], 70)
        self.assertEqual(passes[0]["set"], minutes(65).value.isoformat())
        self.assertEqual(satellite.find_events.call_args_list[1].args[1].value, minutes(60).value)
        save.assert_called_once_with(passes)

    def test_shutdown_during_last_candidate_skips_pass_publication(self):
        stop_event = threading.Event()
        tracker = SatelliteTracker.__new__(SatelliteTracker)
        tracker.timescale = Mock()
        tracker.observer = object()
        tracker.pass_candidate_ids = {12345}
        satellite = Mock(name="satellite")
        tracker.satellites = {12345: satellite}

        def find_events(*args, **kwargs):
            stop_event.set()
            return [], []

        satellite.find_events.side_effect = find_events
        with patch("app.satellite_tracker.save_satellite_passes") as save_passes:
            self.assertEqual(tracker.find_passes(stop_event=stop_event), [])

        satellite.find_events.assert_called_once()
        save_passes.assert_not_called()

    def test_descending_pass_at_search_start_is_recorded(self):
        tracker = SatelliteTracker.__new__(SatelliteTracker)
        tracker.observer = object()
        tracker.pass_candidate_ids = {12345}
        tracker.source_membership = {12345: {"amateur"}}

        reference_time = object()
        tracker.timescale = Mock()
        tracker.timescale.from_datetime.side_effect = [object(), object(), reference_time]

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
            SimpleNamespace(degrees=25.0),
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
                if value is reference_time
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

        reference_time = object()

        tracker.timescale = Mock()
        tracker.timescale.from_datetime.side_effect = [object(), object(), reference_time]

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
            SimpleNamespace(degrees=25.0),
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
                if value is reference_time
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
