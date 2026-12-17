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

    def test_waveform(self):
        from app.transmitter_match import match
        tx = dict(frequency=437485000, modulation='FSK', baudrate=9600, framing='AX.25 G3RUH')
        p = dict(norad=52897,transmitters={'a':tx})
        def choose(rate=None, mod='FSK', protocol='AX25'):
            return match(p,437485000,[protocol],[mod],rate)
        self.assertEqual(choose(),('a',9600))
        self.assertIsNone(choose(1200))
        self.assertIsNone(choose(mod='BPSK'))
        self.assertIsNone(choose(protocol='AX100'))
        p['transmitters']['b']=dict(tx,baudrate=19200)
        self.assertIsNone(choose())
        self.assertEqual(choose('19200'),('b',19200))

    def test_morse_read_but_not_public(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from app.radio_modes import decode
        from app.public_export import public_telemetry
        with tempfile.TemporaryDirectory() as root, patch('app.radio_modes.cw_text',return_value='TEST123'):
            iq=Path(root)/'raw'
            iq.write_bytes(bytes(100))
            result, = decode('CW',iq,8000,'now',437000000)
            self.assertEqual(result['decode_status'],'decoded')
            self.assertFalse(result['metadata']['verified'])
            self.assertIsNone(public_telemetry(dict(decoder='cw',protocol='CW',metadata='{"verified":false}')))

    def test_short_impulse_and_dropout(self):
        import numpy as np
        from app.radio_modes import cw_text, MORSE
        codes={v:k for k,v in MORSE.items()}
        key='000'.join('0'.join('1' if c=='.' else '111' for c in codes[x]) for x in 'TEST123')
        raw=np.zeros((len(key)*800,2),dtype=np.int8)
        raw[:,0]=np.repeat([60*int(x) for x in key],800)
        raw[2700:2780,0]=60
        raw[800:880,0]=0
        self.assertEqual(cw_text(raw,8000),'TEST123')
