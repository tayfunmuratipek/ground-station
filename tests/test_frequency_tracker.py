import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from app.frequency_tracker import FrequencyTracker


class TestFrequencyTracker(unittest.TestCase):

    def setUp(self):
        self.at_time = datetime(
            2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc
        )

        self.satellite_tracker = Mock()
        self.satellite_tracker.get_doppler.return_value = {
            "doppler_shift_hz": -120.5,
            "observed_frequency_hz": 145799879.5,
            "correction_frequency_hz": 145799879.5,
            "radial_velocity_m_s": 248.2,
            "timestamp": self.at_time.isoformat(),
        }

        self.frequency_tracker = FrequencyTracker(
            self.satellite_tracker
        )

    def test_explicit_bandwidth_is_retained_when_doppler_is_unavailable(self):
        self.satellite_tracker.get_doppler.side_effect = RuntimeError("no orbital elements")
        transmitter = {
            "frequency_type": "exact", "low_hz": 145_800_000, "high_hz": 145_800_000,
            "occupied_bandwidth_hz": 12_500,
        }
        task = {
            "norad_id": 25544,
            "low_hz": 145_800_000, "high_hz": 145_800_000,
            "rise_at": self.at_time.isoformat(),
            "set_at": (self.at_time + timedelta(minutes=5)).isoformat(),
            "transmitters": [transmitter],
        }
        estimate, = self.frequency_tracker.estimate_task_rf_bounds([task], self.at_time)
        self.assertEqual(estimate["rf_low_hz"], 145_793_750)
        self.assertEqual(estimate["rf_high_hz"], 145_806_250)
        self.assertNotIn("rf_low_hz", task)

    def test_exact_frequency_is_tracked(self):
        transmitters = [{
            "source": "gr-satellites",
            "low_hz": 145800000,
            "high_hz": 145800000,
            "frequency_type": "exact",
        }]

        result = self.frequency_tracker.track_transmitters(
            norad_id=25544,
            transmitters=transmitters,
            at_time=self.at_time,
        )

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["tracking_status"], "tracked")
        self.assertEqual(
            result[0]["nominal_frequency_hz"],
            145800000.0,
        )
        self.assertEqual(
            result[0]["doppler_shift_hz"],
            -120.5,
        )
        self.assertEqual(
            result[0]["correction_frequency_hz"],
            145799879.5,
        )

        self.satellite_tracker.get_doppler.assert_called_once()

    def test_range_frequency_is_not_tracked(self):
        transmitters = [{
            "source": "satnogs",
            "low_hz": 145800000,
            "high_hz": 145900000,
            "frequency_type": "range",
        }]

        result = self.frequency_tracker.track_transmitters(
            norad_id=25544,
            transmitters=transmitters,
            at_time=self.at_time,
        )

        self.assertEqual(
            result[0]["tracking_status"],
            "not_trackable",
        )
        self.assertIsNone(result[0]["correction_frequency_hz"])
        self.satellite_tracker.get_doppler.assert_not_called()

    def test_incomplete_frequency_is_not_tracked(self):
        transmitters = [{
            "source": "satnogs",
            "low_hz": 145800000,
            "high_hz": 145800000,
            "frequency_type": "incomplete",
        }]

        result = self.frequency_tracker.track_transmitters(
            norad_id=25544,
            transmitters=transmitters,
            at_time=self.at_time,
        )

        self.assertEqual(
            result[0]["tracking_status"],
            "not_trackable",
        )
        self.satellite_tracker.get_doppler.assert_not_called()

    def test_original_transmitter_is_not_modified(self):
        transmitter = {
            "source": "gr-satellites",
            "low_hz": 145800000,
            "high_hz": 145800000,
            "frequency_type": "exact",
        }

        original = dict(transmitter)

        self.frequency_tracker.track_transmitters(
            norad_id=25544,
            transmitters=[transmitter],
            at_time=self.at_time,
        )

        self.assertEqual(transmitter, original)

    def test_doppler_calculation_is_cached_across_tasks(self):
        tasks = [
            {
                "norad_id": 25544,
                "transmitters": [{
                    "source": "gr-satellites",
                    "low_hz": 145800000,
                    "high_hz": 145800000,
                    "frequency_type": "exact",
                }],
            },
            {
                "norad_id": 25544,
                "transmitters": [{
                    "source": "amsat",
                    "low_hz": 145800000,
                    "high_hz": 145800000,
                    "frequency_type": "exact",
                }],
            },
        ]

        result = self.frequency_tracker.track_tasks(
            tasks,
            at_time=self.at_time,
        )

        self.assertEqual(len(result), 2)
        self.assertEqual(
            result[0]["transmitters"][0]["tracking_status"],
            "tracked",
        )
        self.assertEqual(
            result[1]["transmitters"][0]["tracking_status"],
            "tracked",
        )

        self.satellite_tracker.get_doppler.assert_called_once()

    def test_different_frequencies_are_calculated_separately(self):
        tasks = [
            {
                "norad_id": 25544,
                "transmitters": [{
                    "low_hz": 145800000,
                    "frequency_type": "exact",
                }],
            },
            {
                "norad_id": 25544,
                "transmitters": [{
                    "low_hz": 145900000,
                    "frequency_type": "exact",
                }],
            },
        ]

        self.frequency_tracker.track_tasks(
            tasks,
            at_time=self.at_time,
        )

        self.assertEqual(
            self.satellite_tracker.get_doppler.call_count,
            2,
        )

    def test_naive_datetime_is_normalized_to_utc(self):
        naive_time = datetime(2026, 12, 2, 12, 0, 0)

        self.frequency_tracker.track_transmitters(
            norad_id=25544,
            transmitters=[{
                "low_hz": 145800000,
                "frequency_type": "exact",
            }],
            at_time=naive_time,
        )

        call_kwargs = (
            self.satellite_tracker.get_doppler.call_args.kwargs
        )

        self.assertEqual(
            call_kwargs["at_time"].tzinfo,
            timezone.utc,
        )


if __name__ == "__main__":
    unittest.main()
