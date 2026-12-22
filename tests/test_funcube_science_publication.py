import unittest

from app.science_measurements import normalize
from app.observations import (
    public_readings,
    science_headline,
    summary,
)

from test_funcube_whole_orbit_measurements import (
    application,
    record,
)


def message(records, assembled=False):
    report = normalize(application(records, assembled))

    return {
        "norad_id": 39444,
        "satellite_name": "FUNcube-1",
        "decode_status": "decoded",
        "protocol": "AO-40 FEC",
        "metadata": {
            "science_measurements": report,
        },
    }


class SciencePublicationTests(unittest.TestCase):

    def test_single_frame_publication(self):
        msg = message([record(i) for i in range(79, 86)])
        public = {}
        result = summary(msg, public)

        self.assertEqual(result["label"], "Scientific Measurement")
        self.assertEqual(result["measurement_count"], 63)
        self.assertEqual(len(result["readings"]), 7)
        self.assertEqual(result["historical_measurement_count"], 56)
        self.assertIn(
            "thermal_experiment",
            result["measurement_categories"],
        )

    def test_complete_orbit_publication(self):
        msg = message(
            [record(i) for i in range(104)],
            assembled=True,
        )

        result = summary(msg, {})

        self.assertEqual(result["measurement_count"], 832)
        self.assertEqual(len(result["readings"]), 0)
        self.assertEqual(result["historical_measurement_count"], 832)
        self.assertEqual(
            result["measurement_categories"],
            ["temperature", "thermal_experiment"],
        )

        identities = {
            (r["sample_index"], r["name"])
            for r in public_readings(msg["metadata"])
        }

        self.assertEqual(len(identities), 832)

    def test_sample_metadata_preserved(self):
        msg = message([record(79)], assembled=True)
        readings = public_readings(msg["metadata"])

        self.assertEqual(len(readings), 8)

        for reading in readings:
            self.assertEqual(reading["sample_index"], 79)
            self.assertEqual(reading["sample_kind"], "whole_orbit")
            self.assertEqual(reading["sequence_candidate"], 2543)
            self.assertEqual(
                reading["measurement_time_status"], "unknown"
            )
            self.assertFalse(reading["verified"])

    def test_headline_uses_paired_samples(self):
        samples = [record(79), record(80)]

        samples[0]["black_panel_temperature_c"] = 10
        samples[0]["silver_panel_temperature_c"] = 15

        samples[1]["black_panel_temperature_c"] = 30
        samples[1]["silver_panel_temperature_c"] = 32

        msg = message(samples, assembled=True)
        headline = science_headline(
            public_readings(msg["metadata"])
        )

        self.assertIn("2 paired panel samples", headline)
        self.assertIn("2–5", headline)
        self.assertIn("Measurement times unknown", headline)

    def test_unpaired_samples_not_compared(self):
        samples = [
            {
                "sample_index": 79,
                "black_panel_temperature_c": 10,
            },
            {
                "sample_index": 80,
                "silver_panel_temperature_c": 30,
            },
        ]

        msg = message(samples, assembled=True)
        headline = science_headline(
            public_readings(msg["metadata"])
        )

        self.assertNotIn("Temperature difference", headline)
        self.assertIn("2 historical samples", headline)

    def test_partial_message_not_published(self):
        msg = message([record(79)])
        msg["decode_status"] = "partial"

        public = {}
        result = summary(msg, public)

        self.assertNotIn("readings", result)
        self.assertNotIn("decoded_message", public)

    def test_standard_summary_remains_bounded(self):
        msg = message(
            [record(i) for i in range(104)],
            assembled=True,
        )

        msg["norad_id"] = 99999
        result = summary(msg, {})

        self.assertLessEqual(
            len(result.get("readings", [])), 32
        )


if __name__ == "__main__":
    unittest.main()
