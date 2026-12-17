import unittest
from app.decoder_registry import DecoderRegistry, DecoderDefinition
from app.mode_normalizer import normalize_modes


class TestChannelMatch(unittest.TestCase):
    def test_exact_carrier_and_norad(self):
        for fallback in (True, False):
            r = DecoderRegistry()
            r.register(DecoderDefinition("test", protocols={"AX25"}, fallback=fallback,
                         available=True, decoder=list, supported_norad_ids={42},
                         carriers={42: {435000000}}))
            def match(n, f):
                return r.find_compatible(protocols=["AX25"], norad_id=n, frequency_hz=f)
            self.assertTrue(match(42, 435000000))
            self.assertFalse(match(42, 436000000))
            self.assertFalse(match(43, 435000000))

    def test_protocol_aliases(self):
        for value in ("AX100", "AX25"):
            self.assertEqual(normalize_modes([value])["protocols"], [value])
