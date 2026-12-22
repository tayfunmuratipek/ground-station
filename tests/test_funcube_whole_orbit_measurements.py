import unittest

from app.science_measurements import normalize, attach_science


FIELDS = (
    "black_chassis_temperature_c",
    "silver_chassis_temperature_c",
    "black_panel_temperature_c",
    "silver_panel_temperature_c",
    "panel_x_positive_temperature_c",
    "panel_x_negative_temperature_c",
    "panel_y_positive_temperature_c",
    "panel_y_negative_temperature_c",
)


def record(index):
    return {
        "sample_index": index,
        **{name: 20.0 + index / 10 for name in FIELDS},
    }


def application(records, assembled=False):
    app = {
        "decoder": "funcube_1",
        "packet_type": "WO-ASSEMBLED" if assembled else "WO10",
        "sequence_candidate": 2543,
        "records": records,
        "measurement_time_status": "unknown",
    }

    if not assembled:
        app["numeric_fields"] = {
            "panel_x_positive_temperature_c": -10.7105,
            "panel_x_negative_temperature_c": -8.0379,
            "panel_y_positive_temperature_c": -8.462,
            "panel_y_negative_temperature_c": -8.5411,
            "sun_sensor_0_raw": 4,
            "sun_sensor_1_raw": 4,
            "sun_sensor_2_raw": 4,
        }

    return app


class WholeOrbitMeasurementTests(unittest.TestCase):

    def test_single_frame_preserves_all_63_measurements(self):
        report = normalize(application(
            [record(i) for i in range(79, 86)]
        ))

        self.assertEqual(report["measurement_count"], 63)

        historical = [
            m for m in report["measurements"]
            if m.get("sample_kind") == "whole_orbit"
        ]

        self.assertEqual(len(historical), 56)
        self.assertEqual(
            {m["sample_index"] for m in historical},
            set(range(79, 86))
        )

        thermal = [
            m for m in historical
            if m["category"] == "thermal_experiment"
        ]

        self.assertEqual(len(thermal), 28)

    def test_complete_assembled_orbit(self):
        report = normalize(application(
            [record(i) for i in range(104)],
            assembled=True
        ))

        self.assertEqual(report["measurement_count"], 832)

        identities = {
            (m["sample_index"], m["name"])
            for m in report["measurements"]
        }

        self.assertEqual(len(identities), 832)

    def test_duplicate_samples_not_counted_twice(self):
        report = normalize(application(
            [record(79), record(79)],
            assembled=True
        ))

        self.assertEqual(report["measurement_count"], 8)

    def test_invalid_sample_indices_rejected(self):
        report = normalize(application(
            [record(-1), record(104), record(True), record(79)],
            assembled=True
        ))

        self.assertEqual(report["measurement_count"], 8)

    def test_invalid_temperature_rejected(self):
        sample = record(79)
        sample[FIELDS[0]] = float("nan")
        sample[FIELDS[1]] = None

        report = normalize(application(
            [sample],
            assembled=True
        ))

        self.assertEqual(report["measurement_count"], 6)

    def test_historical_time_not_invented(self):
        report = normalize(application(
            [record(79)],
            assembled=True
        ))

        self.assertFalse(report["science_verified"])

        for item in report["measurements"]:
            self.assertEqual(
                item["measurement_time_status"], "unknown"
            )
            self.assertEqual(item["sequence_candidate"], 2543)
            self.assertIsNone(item.get("measured_at"))

    def test_partial_frame_cannot_publish_science(self):
        message = {
            "norad_id": 39444,
            "decode_status": "partial",
            "metadata": {
                "application_telemetry": application([record(79)])
            },
        }

        attach_science(message)

        self.assertNotIn(
            "science_measurements", message["metadata"]
        )

    def test_wrong_satellite_cannot_publish_science(self):
        message = {
            "norad_id": 99999,
            "decode_status": "decoded",
            "metadata": {
                "application_telemetry": application([record(79)])
            },
        }

        attach_science(message)

        self.assertNotIn(
            "science_measurements", message["metadata"]
        )


if __name__ == "__main__":
    unittest.main()
