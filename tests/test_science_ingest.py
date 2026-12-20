import unittest
from app.science_measurements import attach_science, normalize


class ScienceIngest(unittest.TestCase):
    def setUp(self):
        self.app = dict(decoder="cas9_thermal", numeric_fields=[
            dict(name="thermoelectric_generator_voltage_1", value=3.5, raw_hex="0305"),
            dict(name="thermoelectric_generator_temperature_1", value=-12, raw_hex="F4")])
        self.message = dict(norad_id=50466, decode_status="decoded",
                            metadata=dict(application_telemetry=self.app))

    def test_internal_record(self):
        attach_science(self.message)
        report = self.message["metadata"]["science_measurements"]
        self.assertEqual(report["measurement_count"], 2)
        for field in report["measurements"]:
            self.assertFalse(field["science_verified"])
            self.assertIsNone(field["calibrated_value"])
            self.assertIn("provenance", field)

    def test_mismatch_and_bad_crc(self):
        self.message["norad_id"] = 1
        attach_science(self.message)
        self.assertNotIn("science_measurements", self.message["metadata"])
        self.message["norad_id"] = 50466
        self.message["metadata"]["crc_valid"] = False
        attach_science(self.message)
        self.assertNotIn("science_measurements", self.message["metadata"])

    def test_conversion_requires_consistency(self):
        for raw in ("030A", "0304", "zzzz"):
            self.app["numeric_fields"][0]["raw_hex"] = raw
            self.app["numeric_fields"][1]["raw_hex"] = "04"
            self.assertIsNone(normalize(self.app))

    def test_no_assumed_volts_or_unknown_units(self):
        self.app["numeric_fields"][0]["unit"] = "V"
        fields = normalize(self.app)["measurements"]
        self.assertIsNone(fields[0]["unit"])
        self.assertEqual(fields[0]["unit_status"], "unknown")

    def test_units_and_conflicts(self):
        app = dict(decoder="sakhacube_gamma", numeric_fields=[
            dict(name="counts", value=5), dict(name="live_ms", value=1),
            dict(name="baseline_cps", value=10), dict(name="band_1_counts", value=1, unit="Gy")])
        self.assertEqual([x["unit"] for x in normalize(app)["measurements"]],
                         ["count", "ms", "count/s"])

    def test_explicit_measurement_time_only(self):
        self.message["captured_at"] = "2026-12-20T22:00:00+00:00"
        self.app.update(measurement_time_status="verified", measurement_time_source="UTC fixture")
        for value in (None, 42, "not a time", "2026-12-20T19:00:00", "2026-12-20T23:00:00+00:00"):
            self.app["measured_at"] = value
            attach_science(self.message)
            report = self.message["metadata"]["science_measurements"]
            self.assertIsNone(report["measured_at"])
            self.assertEqual(report["measurement_time_status"], "unverified")
            self.assertEqual(report["received_at"], self.message["captured_at"])
        self.app["measured_at"] = "2026-12-20T22:30:00+01:00"
        attach_science(self.message)
        report = self.message["metadata"]["science_measurements"]
        self.assertEqual(report["measured_at"], "2026-12-20T21:30:00+00:00")
        self.assertEqual(report["measurement_time_source"], "UTC fixture")
