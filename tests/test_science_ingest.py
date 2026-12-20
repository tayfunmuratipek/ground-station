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

    def test_science_roundtrip_in_sqlite(self):
        import json
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from app import database
        from app.cas9_telemetry import parse
        from tests.test_cas9_telemetry import frame
        with tempfile.TemporaryDirectory() as d, patch.object(database, "DATABASE_PATH", Path(d)/"db"):
            database.initialize_database()
            self.message.update(captured_at="2026-12-20T22:00:00Z", decoder="gr-satellites",
                                payload_hex=frame().hex(), metadata={"application_telemetry": parse(frame())})
            database.save_message(self.message)
            with database.get_connection() as db:
                meta = json.loads(db.execute("select metadata from messages").fetchone()[0])
            self.assertEqual(meta["science_measurements"]["measurement_count"], 4)
            self.assertIsNone(meta["science_measurements"]["measured_at"])
            self.assertEqual(meta["science_measurements"]["measurements"][3]["raw_value"], -12)

    def test_kaitai_sensor_provenance(self):
        msg = dict(norad_id=66778, decode_status="decoded", metadata={
            "instrument_fields": {"kaitai.foresail1p": {"magnetometer_measurement_y": 13}},
            "telemetry_sources": ["kaitai.foresail1p"]})
        attach_science(msg)
        self.assertEqual(msg["metadata"]["science_measurements"]["measurements"][0]["raw_value"], 13)

    def test_science_frames_and_wrong_owners(self):
        from tests.test_erminaz_telemetry import sensor_frame, parse
        from tests.test_sakhacube_telemetry import gamma_body, parse_body
        for n, packet in [(101098, parse(bytes(sensor_frame()))), (67290, parse_body(bytes(gamma_body())))]:
            msg = dict(norad_id=n, decode_status="decoded", metadata={"application_telemetry": packet})
            attach_science(msg)
            items = msg["metadata"]["science_measurements"]["measurements"]
            self.assertTrue(items)
            self.assertFalse(any(item["science_verified"] for item in items))
            msg["norad_id"] = 1
            attach_science(msg)
            self.assertNotIn("science_measurements", msg["metadata"])

    def test_invalid_source_list(self):
        msg = dict(norad_id=66778, decode_status="decoded", metadata={
            "instrument_fields": {"kaitai.foresail1p": {"magnetometer_measurement_y": 13}},
            "telemetry_sources": True})
        attach_science(msg)
        self.assertNotIn("science_measurements", msg["metadata"])
