import unittest
import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from app.satellite_tracker import SatelliteTracker


class FakeSatellite:
    def __init__(self, name, topocentric):
        self.name = name
        self.topocentric = topocentric
        self.received_time = None

    def __sub__(self, observer):
        return self

    def at(self, skyfield_time):
        self.received_time = skyfield_time
        return self.topocentric


class TestSatelliteTrackerDoppler(unittest.TestCase):

    def setUp(self):
        self.tracker = SatelliteTracker.__new__(SatelliteTracker)

        self.observer = object()
        self.skyfield_time = object()

        self.tracker.observer = self.observer
        self.tracker.timescale = Mock()
        self.tracker.timescale.from_datetime.return_value = (
            self.skyfield_time
        )

        self.topocentric = SimpleNamespace(
            position=SimpleNamespace(
                km=(3.0, 4.0, 0.0),
            ),
            velocity=SimpleNamespace(
                km_per_s=(0.003, 0.004, 0.0),
            ),
        )

        self.satellite = FakeSatellite(
            "Test Satellite",
            self.topocentric,
        )

        self.tracker.satellites = {
            25544: self.satellite,
        }

    def test_calculates_doppler_from_skyfield_state(self):
        frequency = 145_800_000.0

        result = self.tracker.get_doppler(
            25544,
            frequency,
        )

        self.assertAlmostEqual(
            result["radial_velocity_m_s"],
            5.0,
        )

        self.assertAlmostEqual(
            result["doppler_shift_hz"],
            -frequency * 5.0 / 299_792_458.0,
        )

        self.assertAlmostEqual(
            result["observed_frequency_hz"],
            frequency + result["doppler_shift_hz"],
        )

        self.assertEqual(result["norad_id"], 25544)
        self.assertEqual(
            result["satellite_name"],
            "Test Satellite",
        )

    def test_uses_provided_datetime(self):
        at_time = datetime(
            2026,
            12,
            2,
            20,
            0,
            tzinfo=timezone.utc,
        )

        self.tracker.get_doppler(
            25544,
            145_800_000.0,
            at_time=at_time,
        )

        self.tracker.timescale.from_datetime.assert_called_once_with(
            at_time
        )

        self.assertEqual(
            self.satellite.received_time,
            self.skyfield_time,
        )

    def test_naive_datetime_is_treated_as_utc(self):
        at_time = datetime(2026, 12, 2, 20, 0)

        result = self.tracker.get_doppler(
            25544,
            145_800_000.0,
            at_time=at_time,
        )

        converted_time = (
            self.tracker.timescale.from_datetime.call_args.args[0]
        )

        self.assertEqual(converted_time.tzinfo, timezone.utc)
        self.assertEqual(
            result["timestamp"],
            converted_time.isoformat(),
        )

    def test_missing_satellite_raises_key_error(self):
        with self.assertRaises(KeyError):
            self.tracker.get_doppler(
                99999,
                145_800_000.0,
            )

    def test_empty_satellite_list_raises_runtime_error(self):
        self.tracker.satellites = {}

        with self.assertRaises(RuntimeError):
            self.tracker.get_doppler(
                25544,
                145_800_000.0,
            )

class TestSatelliteTrackerDopplerSkyfield(unittest.TestCase):

    def setUp(self):
        from skyfield.api import EarthSatellite, load, wgs84

        self.timescale = load.timescale(builtin=True)

        line1 = (
            "1 25544U 98067A   26336.50000000  "
            ".00010000  00000+0  18000-3 0  9990"
        )

        line2 = (
            "2 25544  51.6400 120.0000 0005000 "
            " 45.0000 315.0000 15.50000000123456"
        )

        self.satellite = EarthSatellite(
            line1,
            line2,
            "TEST ISS",
            self.timescale,
        )

        self.tracker = SatelliteTracker.__new__(SatelliteTracker)
        self.tracker.timescale = self.timescale
        self.tracker.observer = wgs84.latlon(
            latitude_degrees=28.1,
            longitude_degrees=-15.4,
            elevation_m=20,
        )
        self.tracker.satellites = {
            25544: self.satellite,
        }

    def test_real_skyfield_state_produces_finite_doppler(self):
        at_time = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)

        result = self.tracker.get_doppler(
            25544,
            145_800_000.0,
            at_time=at_time,
        )

        self.assertTrue(
            all(
                isinstance(value, (int, float))
                and math.isfinite(value)
                for value in (
                    result["radial_velocity_m_s"],
                    result["doppler_shift_hz"],
                    result["observed_frequency_hz"],
                    result["correction_frequency_hz"],
                )
            )
        )

        self.assertEqual(result["norad_id"], 25544)
        self.assertEqual(result["satellite_name"], "TEST ISS")

    def test_tracker_result_matches_direct_skyfield_calculation(self):
        from app.doppler import calculate_doppler_from_state

        at_time = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)

        topocentric = (
            self.satellite - self.tracker.observer
        ).at(self.timescale.from_datetime(at_time))

        expected = calculate_doppler_from_state(
            tuple(value * 1000.0 for value in topocentric.position.km),
            tuple(
                value * 1000.0
                for value in topocentric.velocity.km_per_s
            ),
            145_800_000.0,
        )

        actual = self.tracker.get_doppler(
            25544,
            145_800_000.0,
            at_time=at_time,
        )

        self.assertAlmostEqual(
            actual["radial_velocity_m_s"],
            expected["radial_velocity_m_s"],
            places=9,
        )

        self.assertAlmostEqual(
            actual["doppler_shift_hz"],
            expected["doppler_shift_hz"],
            places=9,
        )

    def test_doppler_changes_over_time_and_reverses_direction(self):
        start_time = datetime(
            2026, 12, 2, 20, 0,
            tzinfo=timezone.utc,
        )

        radial_velocities = []
        correction_frequencies = []

        for minute in range(0, 181, 5):
            at_time = start_time + timedelta(minutes=minute)

            result = self.tracker.get_doppler(
                25544,
                145_800_000.0,
                at_time=at_time,
            )

            radial_velocities.append(
                result["radial_velocity_m_s"]
            )

            correction_frequencies.append(
                result["correction_frequency_hz"]
            )

        self.assertTrue(
            any(value < 0 for value in radial_velocities),
            "Expected at least one approaching observation.",
        )

        self.assertTrue(
            any(value > 0 for value in radial_velocities),
            "Expected at least one receding observation.",
        )

        self.assertGreater(
            max(correction_frequencies)
            - min(correction_frequencies),
            1.0,
            "Doppler correction should change over time.",
        )

if __name__ == "__main__":
    unittest.main()
