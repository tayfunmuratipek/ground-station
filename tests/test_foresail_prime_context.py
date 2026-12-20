import unittest

from app.decoder_context import build_decoder_contexts
from app.gr_satellites_decoder import installed_carriers
from app.signal_profiles import channel_profile
from app.transmitter_match import match


class ForesailPrimeTests(unittest.TestCase):

    def transmitter(self, **overrides):
        tx = {
            "norad_id": 66778,
            "satellite_name": "FORESAIL-1 PRIME",
            "source": "amsat",
            "frequency_type": "exact",
            "low_hz": 437125000,
            "high_hz": 437125000,
            "mode": "9k6_MSK",
            "modulation": None,
            "baudrate": None,
            "framing": None,
        }
        tx.update(overrides)
        return tx

    def contexts(self, *tx):
        return build_decoder_contexts({
            "transmitters": list(tx)
        })

    def test_context(self):
        contexts = self.contexts(self.transmitter())
        self.assertEqual(len(contexts), 1)
        ctx = contexts[0]
        self.assertEqual(ctx["norad_id"], 66778)
        self.assertEqual(ctx["frequency_hz"], 437125000)
        self.assertEqual(ctx["modulation"], "FSK")
        self.assertEqual(ctx["protocol"], "SATYAML.FORESAIL-1")
        self.assertEqual(ctx["symbol_rate"], 9600)

    def test_duplicate_sources(self):
        self.assertEqual(len(self.contexts(
            self.transmitter(),
            self.transmitter(source="satnogs")
        )), 1)

    def test_wrong_identity(self):
        self.assertEqual(
            self.contexts(self.transmitter(norad_id=98467)),
            []
        )

    def test_wrong_frequency(self):
        self.assertEqual(
            self.contexts(self.transmitter(
                low_hz=437250000,
                high_hz=437250000
            )),
            []
        )

    def test_frequency_range(self):
        self.assertEqual(
            self.contexts(self.transmitter(
                frequency_type="range",
                high_hz=437150000
            )),
            []
        )

    def test_channel_profile(self):
        ctx = self.contexts(self.transmitter())[0]
        self.assertIsNotNone(channel_profile(ctx))

    def test_waveform_match(self):
        _, _, profiles = installed_carriers("config/satyaml")

        result = match(
            profiles[66778],
            437125000,
            ["SATYAML.FORESAIL-1"],
            ["FSK"],
            9600
        )

        self.assertIsNotNone(result)
        self.assertEqual(result[1], 9600)


if __name__ == "__main__":
    unittest.main()
