import unittest

from app.signal_identity import build_signal_key


class TestSignalIdentity(unittest.TestCase):

    def setUp(self):
        self.context = {
            "norad_id": 25544,
            "frequency_hz": 145800000,
            "modulation": "AFSK",
            "protocol": "AX25",
            "symbol_rate": 1200,
            "data_formats": ["AX25", "KISS"],
        }

    def test_equivalent_signals_have_same_key(self):
        equivalent = {
            **self.context,
            "norad_id": "25544",
            "frequency_hz": "145800000",
            "modulation": " afsk ",
            "protocol": " ax25 ",
            "symbol_rate": "1200",
            "data_formats": ["kiss", "ax25", "AX25"],
        }

        self.assertEqual(
            build_signal_key(self.context),
            build_signal_key(equivalent),
        )

    def test_different_signal_parameters_have_different_keys(self):
        original = build_signal_key(self.context)

        changes = {
            "norad_id": 25545,
            "frequency_hz": 145825000,
            "modulation": "FSK",
            "protocol": "CCSDS",
            "symbol_rate": 9600,
            "data_formats": ["RAW"],
        }

        for field, value in changes.items():
            with self.subTest(field=field):
                changed = {
                    **self.context,
                    field: value,
                }

                self.assertNotEqual(
                    original,
                    build_signal_key(changed),
                )

    def test_dynamic_metadata_does_not_change_identity(self):
        changed = {
            **self.context,
            "transmitter_name": "Another transmitter label",
            "satellite_name": "Another satellite label",
            "decoder": "another-decoder",
            "decoder_version": "2.0",
            "doppler_shift_hz": 3000,
            "observed_frequency_hz": 145803000,
            "tracking_status": "tracked",
        }

        self.assertEqual(
            build_signal_key(self.context),
            build_signal_key(changed),
        )

    def test_explicit_parameters_match_context_parameters(self):
        self.assertEqual(
            build_signal_key(self.context),
            build_signal_key(
                self.context,
                data_formats=["KISS", "AX25"],
                symbol_rate=1200,
            ),
        )

        self.assertNotEqual(
            build_signal_key(self.context),
            build_signal_key(
                self.context,
                data_formats=[],
                symbol_rate=1200,
            ),
        )

    def test_invalid_signal_parameters_are_rejected(self):
        invalid_values = [
            ("norad_id", 0),
            ("frequency_hz", 0),
            ("frequency_hz", float("nan")),
            ("frequency_hz", float("inf")),
            ("modulation", ""),
            ("protocol", ""),
            ("symbol_rate", 0),
            ("symbol_rate", float("nan")),
            ("symbol_rate", float("inf")),
        ]

        for field, value in invalid_values:
            with self.subTest(field=field, value=value):
                changed = {
                    **self.context,
                    field: value,
                }

                with self.assertRaises(ValueError):
                    build_signal_key(changed)


if __name__ == "__main__":
    unittest.main()
