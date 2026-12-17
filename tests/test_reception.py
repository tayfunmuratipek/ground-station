import unittest
from app.decoder_context import build_decoder_contexts
from app.signal_profiles import channel_profile


class Reception(unittest.TestCase):
    def test_miman(self):
        tx = dict(norad_id=52900, satellite_name='MIMAN', low_hz=436500000,
                  high_hz=436500000, frequency_type='exact', modulation='FSK',
                  framing='AX100 ASM+Golay')
        ctx, = build_decoder_contexts({'transmitters':[tx,dict(tx,baudrate=2400)]})
        self.assertEqual(ctx['symbol_rate'],2400)
        self.assertEqual(channel_profile(dict(ctx,symbol_rate=None)),(40000,96000,1000))
        self.assertIsNone(channel_profile(dict(ctx,symbol_rate=None,norad_id=1)))
