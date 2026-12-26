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

    def test_netsat_catalog_overlap_dispatches_once_per_segment(self):
        from unittest.mock import Mock, patch
        from app.capture_pipeline import CapturePipeline
        common = dict(norad_id=46507, satellite_name="NETSAT-2",
                      low_hz=435600000, high_hz=435600000)
        full = self.make_transmitter(**common, source="gr_satellites",
            mode="FSK / 9600 baud / AX.25 G3RUH", modulation="FSK",
            framing="AX.25 G3RUH", baudrate=9600, transmitter_name="9k6 FSK downlink")
        partial = self.make_transmitter(**common, source="satnogs",
            mode="FSK AX.25 G3RUH", modulation=None, framing=None,
            baudrate=None, transmitter_name=None)
        decoder = Mock()
        decoder.process_recording.return_value = {"status": "pending"}
        pipeline = CapturePipeline(iq_storage=Mock(), decoder_pipeline=decoder)
        with patch("app.capture_pipeline.database.record_decode_dispatch_result"):
            for sid, rows in enumerate(([partial, full], [full, partial]), 1):
                pipeline._decode_recording({"iq_file_path": f"{sid}.iq"},
                    {"transmitters": rows}, "session", sid, enqueue_only=True)
        self.assertEqual([call.kwargs["symbol_rate"] for call in
                          decoder.process_recording.call_args_list], [9600, 9600])

    def test_distinct_rates_carriers_and_satellites_survive(self):
        tx = self.make_transmitter()
        rows = [tx, dict(tx, baudrate="9600"), dict(tx, baudrate=4800),
                dict(tx, norad_id=12346, baudrate=None),
                dict(tx, low_hz=145900000, high_hz=145900000, baudrate=None),
                dict(tx, modulation="FSK", mode="FSK", baudrate=None)]
        result = build_decoder_contexts({"transmitters": rows})
        self.assertEqual([c["symbol_rate"] for c in result], [9600, 4800, None, None, None])

    def test_unknown_rate_is_retained_once_without_a_valid_rate(self):
        tx = self.make_transmitter(baudrate=None)
        rows = [tx, dict(tx, transmitter_name="another label"), dict(tx, baudrate=-1)]
        result = build_decoder_contexts({"transmitters": rows})
        self.assertEqual([c["symbol_rate"] for c in result], [None, -1])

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

    def test_eqsl_mixed_modes(self):
        tx = self.make_transmitter(
            norad_id=68792,
            satellite_name="FSI-SAT2",
            low_hz=437175000,
            high_hz=437175000,
            mode="CW AFSK GMSK SSTV",
            modulation=None,
            framing=None,
            baudrate=None,
        )

        contexts = build_decoder_contexts({"transmitters": [tx]})

        self.assertEqual(
            {c["protocol"] for c in contexts},
            {"CW", "SSTV"},
        )
        self.assertTrue(
            all(c["symbol_rate"] is None for c in contexts)
        )

        # Other satellites retain the existing ambiguity filter.
        tx["norad_id"] = 12345
        self.assertEqual(
            build_decoder_contexts({"transmitters": [tx]}),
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
