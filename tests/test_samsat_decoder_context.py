import unittest

from app.decoder_context import build_decoder_contexts


class SamsatDecoderContextTests(unittest.TestCase):

    def transmitter(self, **overrides):
        tx = {
            "norad_id": 61784,
            "satellite_name": "SAMSAT-IONOSPHERE (RS75S)",
            "source": "satnogs",
            "description": "FSK1k2 - AX.25 Beacon",
            "frequency_type": "exact",
            "low_hz": 437400000.0,
            "high_hz": 437400000.0,
            "mode": "FSK",
            "modulation": None,
            "baudrate": None,
            "framing": None,
        }
        tx.update(overrides)
        return tx

    def contexts(self, *transmitters):
        return build_decoder_contexts({
            "transmitters": list(transmitters)
        })

    def test_missing_structured_metadata(self):
        contexts = self.contexts(self.transmitter())
        self.assertEqual(len(contexts), 1)
        ctx = contexts[0]
        self.assertEqual(ctx["norad_id"], 61784)
        self.assertEqual(ctx["frequency_hz"], 437400000)
        self.assertEqual(ctx["modulation"], "FSK")
        self.assertEqual(ctx["protocol"], "AX25")
        self.assertEqual(ctx["symbol_rate"], 1200)

    def test_duplicate_catalog_sources(self):
        contexts = self.contexts(
            self.transmitter(),
            self.transmitter(source="amsat", mode="1k2 FSK"),
        )
        self.assertEqual(len(contexts), 1)

    def test_other_satellite_not_overridden(self):
        self.assertEqual(
            self.contexts(self.transmitter(norad_id=99999)),
            [],
        )

    def test_other_frequency_not_overridden(self):
        self.assertEqual(
            self.contexts(self.transmitter(
                low_hz=437500000,
                high_hz=437500000,
            )),
            [],
        )

    def test_frequency_range_rejected(self):
        self.assertEqual(
            self.contexts(self.transmitter(
                frequency_type="range",
                high_hz=437500000,
            )),
            [],
        )

    def test_missing_identity_rejected(self):
        self.assertEqual(
            self.contexts(self.transmitter(satellite_name=None)),
            [],
        )


if __name__ == "__main__":
    unittest.main()
