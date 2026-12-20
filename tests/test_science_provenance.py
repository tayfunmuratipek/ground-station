import unittest

from app.science_provenance import provenance
from app.science_measurements import normalize


class ScienceProvenanceTests(unittest.TestCase):

    def field(self, name, status="unverified"):
        return {
            "name": name,
            "calibration_status": status,
        }

    def test_funcube_temperature(self):
        result = provenance(
            "funcube_1",
            self.field(
                "black_panel_temperature_c",
                "parser_defined",
            ),
        )
        self.assertEqual(
            result["rule_id"], "funcube_temperature"
        )
        self.assertEqual(
            result["method"], "parser_conversion"
        )
        self.assertIsNone(result["formula"])

    def test_funcube_sun_sensor(self):
        result = provenance(
            "funcube_1",
            self.field("sun_sensor_0_raw", "raw"),
        )
        self.assertEqual(
            result["method"], "raw_extraction"
        )

    def test_cas9_voltage(self):
        result = provenance(
            "cas9_thermal",
            self.field(
                "thermoelectric_generator_voltage_1",
                "parser_defined",
            ),
        )
        self.assertEqual(
            result["formula"], "byte_0 + byte_1 / 10"
        )

    def test_cas9_temperature(self):
        result = provenance(
            "cas9_thermal",
            self.field(
                "thermoelectric_generator_temperature_1"
            ),
        )
        self.assertEqual(
            result["method"],
            "signed_integer_extraction",
        )

    def test_erminaz_raw(self):
        result = provenance(
            "erminaz_science",
            self.field("radiation_counts", "raw"),
        )
        self.assertEqual(
            result["rule_id"], "erminaz_raw"
        )

    def test_erminaz_magnitude(self):
        result = provenance(
            "erminaz_science",
            self.field(
                "magnetic_field_magnitude_candidate"
            ),
        )
        self.assertEqual(
            result["method"],
            "mathematical_derivation",
        )
        self.assertFalse(
            result["physical_calibration_verified"]
        )

    def test_sakha_temperature(self):
        result = provenance(
            "sakhacube_gamma",
            self.field(
                "hv_temperature", "parser_defined"
            ),
        )
        self.assertEqual(
            result["formula"], "raw * 0.1"
        )

    def test_sakha_count_rate(self):
        result = provenance(
            "sakhacube_gamma",
            self.field("gamma_count_rate_candidate"),
        )
        self.assertEqual(
            result["formula"],
            "counts * 1000 / live_ms",
        )
        self.assertEqual(
            result["evidence"], "experimental"
        )

    def test_sakha_raw(self):
        result = provenance(
            "sakhacube_gamma",
            self.field("counts", "raw"),
        )
        self.assertEqual(
            result["rule_id"], "sakha_raw"
        )

    def test_unknown_decoder(self):
        self.assertIsNone(provenance(
            "unknown",
            self.field("temperature", "raw"),
        ))

    def test_unknown_field(self):
        self.assertIsNone(provenance(
            "funcube_1",
            self.field("unknown", "raw"),
        ))

    def test_invalid_input(self):
        self.assertIsNone(
            provenance("funcube_1", None)
        )

    def test_no_automatic_validation(self):
        result = provenance(
            "erminaz_science",
            self.field("radiation_counts", "raw"),
        )
        self.assertFalse(
            result["independently_validated"]
        )
        self.assertFalse(
            result["physical_calibration_verified"]
        )
        self.assertFalse(
            result["real_rf_validated"]
        )

    def test_decoder_version(self):
        result = provenance(
            "erminaz_science",
            self.field("radiation_counts", "raw"),
            "0.1.0",
        )
        self.assertEqual(
            result["decoder_version"], "0.1.0"
        )

    def test_adapter_integration(self):
        result = normalize({
            "decoder": "erminaz_science",
            "decoder_version": "0.1.0",
            "numeric_fields": [{
                "name": "radiation_counts",
                "value": 42,
                "unit": "count",
                "raw_hex": "002A",
            }],
        })

        field = result["measurements"][0]

        self.assertEqual(
            field["provenance"]["rule_id"],
            "erminaz_raw",
        )
        self.assertEqual(field["raw_value"], 42)
        self.assertIsNone(field["calibrated_value"])
        self.assertFalse(field["science_verified"])


if __name__ == "__main__":
    unittest.main()
