import unittest

from app.science_calibration import (
    measurement,
    safe_number,
    valid_number,
    valid_hex,
)


class ScienceCalibrationTests(unittest.TestCase):

    def test_unverified_measurement(self):
        result = measurement("temperature", 24)
        self.assertEqual(result["decoded_value"], 24)
        self.assertIsNone(result["calibrated_value"])
        self.assertIsNone(result["unit"])
        self.assertFalse(result["science_verified"])

    def test_raw_measurement(self):
        result = measurement(
            "radiation_counts", 42,
            raw_value=42,
            raw_hex="002A",
            unit="count",
            calibration_status="raw",
        )
        self.assertEqual(result["raw_value"], 42)
        self.assertEqual(result["raw_hex"], "002A")

    def test_parser_defined_measurement(self):
        result = measurement(
            "temperature", 24.5,
            raw_value=245,
            unit="degC",
            calibration_status="parser_defined",
            calibration_source="Kaitai SbcBeacon",
            calibration_formula="raw * 0.1",
        )
        self.assertEqual(result["decoded_value"], 24.5)
        self.assertIsNone(result["calibrated_value"])
        self.assertFalse(result["science_verified"])

    def test_large_integer_precision(self):
        value = 2**64 - 1
        self.assertEqual(safe_number(value), str(value))

    def test_large_negative_integer(self):
        value = -(2**63)
        self.assertEqual(safe_number(value), str(value))

    def test_normal_integer(self):
        self.assertEqual(safe_number(42), 42)

    def test_negative_temperature(self):
        result = measurement("temperature", -12)
        self.assertEqual(result["decoded_value"], -12)

    def test_nonfinite_numbers(self):
        for value in (
            float("nan"),
            float("inf"),
            float("-inf"),
        ):
            self.assertFalse(valid_number(value))
            with self.assertRaises(ValueError):
                measurement("temperature", value)

    def test_boolean_rejected(self):
        self.assertFalse(valid_number(True))
        with self.assertRaises(ValueError):
            measurement("temperature", True)

    def test_invalid_hex(self):
        for value in ("ABC", "ZZ", "", "AA BB"):
            self.assertFalse(valid_hex(value))
            with self.assertRaises(ValueError):
                measurement("sensor", 1, raw_hex=value)

    def test_valid_hex(self):
        self.assertTrue(valid_hex("00ffAA"))

    def test_unknown_calibration_state(self):
        with self.assertRaises(ValueError):
            measurement(
                "sensor", 1,
                calibration_status="unknown_state",
            )

    def test_unknown_quality_state(self):
        with self.assertRaises(ValueError):
            measurement(
                "sensor", 1,
                quality_status="unknown_state",
            )

    def test_missing_parser_source(self):
        with self.assertRaises(ValueError):
            measurement(
                "sensor", 1,
                calibration_status="parser_defined",
            )

    def test_no_automatic_scientific_validation(self):
        for state in ("documented", "validated"):
            with self.assertRaises(ValueError):
                measurement(
                    "sensor", 1,
                    calibration_status=state,
                )

    def test_quality_preserved(self):
        result = measurement(
            "radiation", 50,
            quality_status="questionable",
        )
        self.assertEqual(
            result["quality_status"], "questionable"
        )
        self.assertFalse(result["science_verified"])

    def test_invalid_offset(self):
        for offset in (-1, 1.5, True):
            with self.assertRaises(ValueError):
                measurement(
                    "sensor", 1,
                    byte_offset=offset,
                )

    def test_invalid_name(self):
        for name in ("", None, "a" * 193):
            with self.assertRaises(ValueError):
                measurement(name, 1)


if __name__ == "__main__":
    unittest.main()
