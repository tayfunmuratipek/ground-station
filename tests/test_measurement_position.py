import unittest
from unittest.mock import Mock
from app.public_metadata import PublicMetadata, timestamp, merge_reception_metadata


class MeasurementPosition(unittest.TestCase):
    def setUp(self):
        self.target = PublicMetadata.__new__(PublicMetadata)
        self.received = timestamp("2026-12-20T20:01:00+00:00")
        self.measured = "2026-12-20T20:00:00+00:00"
        self.report = dict(measurement_count=1, measured_at=self.measured,
                           measurement_time_status="verified", measurement_time_source="UTC fixture")
        self.meta = {"science_measurements": self.report}

    def test_epoch(self):
        self.target.orbital = Mock(return_value={"satellite_position": {"timestamp": self.measured}})
        self.assertEqual(self.target.measurement_position(50466, self.received, self.meta),
                         {"timestamp": self.measured})
        self.target.orbital.assert_called_once_with(50466, timestamp(self.measured), None)

    def test_no_fallback_to_reception(self):
        self.report["measurement_time_status"] = "unverified"
        self.target.orbital = Mock()
        self.assertIsNone(self.target.measurement_position(50466, self.received, self.meta))
        self.target.orbital.assert_not_called()

    def test_stale_elements(self):
        self.target.catalog = {50466: [(timestamp("2026-12-17T00:00:00Z"), {}, "test")]}
        self.assertIsNone(self.target.measurement_position(50466, self.received, self.meta))

    def test_remove_stale_estimate(self):
        old = {"measurement_position": {"timestamp": self.measured}, "satellite_position": {"latitude": 20}}
        result = merge_reception_metadata(old, {"application_telemetry": {"decoder": "cas9_thermal"}})
        self.assertNotIn("measurement_position", result)
        self.assertEqual(result["satellite_position"], old["satellite_position"])
