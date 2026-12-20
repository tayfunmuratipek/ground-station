import copy
import unittest

from app.science_measurements import normalize


class ScienceMeasurementsTests(unittest.TestCase):

    def app(self, decoder, fields, **extra):
        return {
            "decoder": decoder,
            "numeric_fields": fields,
            **extra,
        }

    def test_unknown_decoder(self):
        self.assertIsNone(normalize(
            self.app("unknown", {"temperature": 25})
        ))

    def test_funcube_temperature(self):
        result = normalize(self.app(
            "funcube_1",
            {"black_panel_temperature_c": 24.5}
        ))
        field = result["measurements"][0]

        self.assertEqual(field["decoded_value"], 24.5)
        self.assertEqual(field["unit"], "degC")
        self.assertEqual(
            field["calibration_status"], "parser_defined"
        )
        self.assertIsNone(field["raw_value"])
        self.assertIsNone(field["calibrated_value"])

    def test_funcube_panel_category(self):
        result = normalize(self.app(
            "funcube_1",
            {"panel_x_positive_temperature_c": 12}
        ))
        self.assertEqual(
            result["measurements"][0]["category"],
            "temperature",
        )

    def test_funcube_raw_sun_sensor(self):
        result = normalize(self.app(
            "funcube_1",
            {"sun_sensor_0_raw": 42}
        ))
        self.assertEqual(
            result["measurements"][0]["raw_value"], 42
        )

    def test_cas9_voltage(self):
        result = normalize(self.app(
            "cas9_thermal",
            [{
                "name": "thermoelectric_generator_voltage_1",
                "value": 3.5,
                "raw_hex": "0305",
                "byte_offset": 72,
                "unit": None,
            }]
        ))
        field = result["measurements"][0]

        self.assertEqual(field["raw_hex"], "0305")
        self.assertEqual(field["decoded_value"], 3.5)
        self.assertIsNone(field["raw_value"])
        self.assertIsNone(field["unit"])
        self.assertIsNone(field["calibrated_value"])

    def test_cas9_temperature(self):
        result = normalize(self.app(
            "cas9_thermal",
            [{
                "name": "thermoelectric_generator_temperature_1",
                "value": -12,
                "raw_hex": "F4",
            }]
        ))
        self.assertEqual(
            result["measurements"][0]["raw_value"], -12
        )

    def test_erminaz_raw_counts(self):
        result = normalize(self.app(
            "erminaz_science",
            [{
                "name": "radiation_counts",
                "value": 42,
                "unit": "count",
                "raw_hex": "002A",
            }]
        ))
        field = result["measurements"][0]
        self.assertEqual(field["raw_value"], 42)
        self.assertEqual(field["calibration_status"], "raw")

    def test_erminaz_timestamp_precision(self):
        value = 2**64 - 1
        result = normalize(self.app(
            "erminaz_science",
            [{
                "name": "sensor_timestamp_raw",
                "value": value,
                "raw_hex": "FFFFFFFFFFFFFFFF",
            }]
        ))
        field = result["measurements"][0]
        self.assertEqual(field["raw_value"], str(value))
        self.assertEqual(field["decoded_value"], str(value))

    def test_erminaz_unknown_magnetic_unit(self):
        result = normalize(self.app(
            "erminaz_science",
            [{
                "name": "magnetic_field_x",
                "value": 12.5,
            }]
        ))
        self.assertIsNone(
            result["measurements"][0]["unit"]
        )

    def test_erminaz_derived_magnitude(self):
        result = normalize(self.app(
            "erminaz_science",
            [{
                "name": "magnetic_field_magnitude_candidate",
                "value": 42.2,
                "derived": True,
            }]
        ))
        field = result["measurements"][0]
        self.assertIsNone(field["raw_value"])
        self.assertIsNone(field["calibrated_value"])
        self.assertEqual(
            field["calibration_status"], "unverified"
        )

    def test_sakha_temperature_conversion(self):
        result = normalize(self.app(
            "sakhacube_gamma",
            [
                {
                    "name": "hv_temperature_raw",
                    "value": 245,
                    "raw_hex": "F500",
                    "byte_offset": 36,
                },
                {
                    "name": "hv_temperature",
                    "value": 24.5,
                    "unit": "degC",
                    "derived": True,
                },
            ]
        ))
        field = result["measurements"][1]
        self.assertEqual(field["raw_value"], 245)
        self.assertEqual(field["decoded_value"], 24.5)
        self.assertEqual(field["raw_hex"], "F500")
        self.assertEqual(field["byte_offset"], 36)
        self.assertEqual(
            field["byte_offset_origin"], "gamma_body"
        )

    def test_sakha_invalid_conversion(self):
        result = normalize(self.app(
            "sakhacube_gamma",
            [
                {"name": "hv_temperature_raw", "value": 245},
                {
                    "name": "hv_temperature",
                    "value": 99,
                    "derived": True,
                },
            ]
        ))
        self.assertEqual(result["measurement_count"], 1)

    def gamma_fields(self, rate=50):
        return [
            {"name": "counts", "value": 450},
            {"name": "live_ms", "value": 9000},
            {"name": "interval_ms", "value": 10000},
            {
                "name": "gamma_count_rate_candidate",
                "value": rate,
                "unit": "count/s",
                "derived": True,
            },
        ]

    def test_sakha_count_rate(self):
        result = normalize(self.app(
            "sakhacube_gamma",
            self.gamma_fields(),
            measurement_quality="candidate_valid",
        ))
        field = result["measurements"][-1]
        self.assertEqual(field["decoded_value"], 50)
        self.assertIsNone(field["calibrated_value"])

    def test_sakha_questionable_rate_rejected(self):
        result = normalize(self.app(
            "sakhacube_gamma",
            self.gamma_fields(),
            measurement_quality="questionable",
        ))
        self.assertEqual(result["measurement_count"], 3)

    def test_sakha_incorrect_rate_rejected(self):
        result = normalize(self.app(
            "sakhacube_gamma",
            self.gamma_fields(rate=99),
            measurement_quality="candidate_valid",
        ))
        self.assertEqual(result["measurement_count"], 3)

    def test_input_not_modified(self):
        app = self.app(
            "erminaz_science",
            [{"name": "radiation_counts", "value": 42}]
        )
        original = copy.deepcopy(app)
        normalize(app)
        self.assertEqual(app, original)

    def test_no_verified_science(self):
        result = normalize(self.app(
            "erminaz_science",
            [{"name": "radiation_counts", "value": 42}],
            science_payload_verified=True,
        ))
        self.assertFalse(result["science_verified"])
        self.assertFalse(
            result["measurements"][0]["science_verified"]
        )

    def test_invalid_values_skipped(self):
        result = normalize(self.app(
            "erminaz_science",
            [
                {"name": "bad", "value": float("nan")},
                {"name": "bad2", "value": True},
                {"name": "good", "value": 42},
            ]
        ))
        self.assertEqual(result["measurement_count"], 1)

    def test_inactive_gamma_band_preserved(self):
        result = normalize(self.app(
            "sakhacube_gamma",
            [{
                "name": "band_7_counts",
                "value": 0,
                "band_active": False,
            }]
        ))
        self.assertFalse(
            result["measurements"][0]["band_active"]
        )


if __name__ == "__main__":
    unittest.main()
