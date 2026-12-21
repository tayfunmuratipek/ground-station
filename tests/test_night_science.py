import unittest
from app.decoder_context import build_decoder_contexts


def tx(n, hz, mode):
    return dict(norad_id=n, satellite_name=str(n), low_hz=hz, high_hz=hz,
                frequency_type='exact', mode=mode)


class ScienceNight(unittest.TestCase):
    def test_arica_mixed_and_duplicate(self):
        rows = [tx(68796, 436830000, mode) for mode in ('4k8_GMSK CW', 'CW')]
        result = build_decoder_contexts(dict(transmitters=rows))
        self.assertEqual([(c['modulation'], c['protocol'], c['symbol_rate']) for c in result],
                         [('GMSK', 'AX25', 4800), ('CW', 'CW', None)])
