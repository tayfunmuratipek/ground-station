import unittest

from app.decoder_context import build_decoder_contexts


class TestDecoderContext(unittest.TestCase):

    def make_transmitter(self, **overrides):
        transmitter = {
            "norad_id": 12345,
            "satellite_name": "Test Satellite",
            "low_hz": 145800000,
            "high_hz": 145800000,
            "frequency_type": "exact",
            "mode": "GMSK",
            "modulation": "GMSK",
            "framing": "AX.25",
            "baudrate": 9600,
            "transmitter_name": "Telemetry",
        }
        transmitter.update(overrides)
        return transmitter

    def test_builds_context_from_valid_transmitter(self):
        segment = {
            "transmitters": [
                self.make_transmitter(),
            ],
        }

        contexts = build_decoder_contexts(segment)

        self.assertEqual(len(contexts), 1)
        self.assertEqual(
            contexts[0],
            {
                "norad_id": 12345,
                "satellite_name": "Test Satellite",
                "frequency_hz": 145800000.0,
                "modulation": "GMSK",
                "protocol": "AX25",
                "data_formats": [],
                "symbol_rate": 9600,
                "transmitter_name": "Telemetry",
            },
        )

    def test_skips_transmitter_without_protocol(self):
        segment = {
            "transmitters": [
                self.make_transmitter(framing=None),
            ],
        }

        self.assertEqual(
            build_decoder_contexts(segment),
            [],
        )

    def test_skips_transmitter_with_ambiguous_modulation(self):
        segment = {
            "transmitters": [
                self.make_transmitter(
                    mode="GMSK BPSK",
                    modulation=None,
                ),
            ],
        }

        self.assertEqual(
            build_decoder_contexts(segment),
            [],
        )

    def test_skips_frequency_range(self):
        segment = {
            "transmitters": [
                self.make_transmitter(
                    low_hz=145700000,
                    high_hz=145800000,
                ),
            ],
        }

        self.assertEqual(
            build_decoder_contexts(segment),
            [],
        )

    def test_skips_non_exact_frequency_types_even_when_bounds_match(self):
        for frequency_type in ("incomplete", "range", None):
            with self.subTest(frequency_type=frequency_type):
                segment = {
                    "transmitters": [
                        self.make_transmitter(
                            frequency_type=frequency_type,
                            low_hz=145800000,
                            high_hz=145800000,
                        ),
                    ],
                }

                self.assertEqual(
                    build_decoder_contexts(segment),
                    [],
                )

    def test_skips_missing_satellite_metadata(self):
        segment = {
            "transmitters": [
                self.make_transmitter(norad_id=None),
            ],
        }

        self.assertEqual(
            build_decoder_contexts(segment),
            [],
        )


if __name__ == "__main__":
    unittest.main()
