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

    def test_asrtu_coverage(self):
        from app.decoder_context import with_image_carrier
        beacon = tx(61781, 435400000, 'BPSK')
        self.assertEqual(with_image_carrier([beacon], 435400000, 240000), [beacon])
        rows = with_image_carrier([beacon], 435986186, 2000000)
        rows.append(tx(61781, 436210000, 'BPSK'))
        image = [c for c in build_decoder_contexts(dict(transmitters=rows))
                 if c['frequency_hz'] == 436210000]
        self.assertEqual(len(image), 1)
        self.assertEqual(image[0]['data_formats'], ['SSDV'])
        from app.ssdv import image_packet
        raw = bytes.fromhex('0322000000000000010104') + bytes(212)
        self.assertEqual(image_packet(raw, image[0])[7:12], raw[6:11])
        self.assertIsNone(image_packet(raw, dict(image[0], frequency_hz=435400000)))
        self.assertIsNone(image_packet(raw[:-1], image[0]))

    def test_science_audit(self):
        from app.science_audit import gaps
        t = dict(norad=68796, hz=436830000)
        cw = dict(**t, modulation='CW', protocol='CW', baud=None)
        self.assertIn("GMSK", gaps([t, t], [cw], t['hz'], 240000)[0])
        gsm = dict(**t, modulation='GMSK', protocol='AX25', baud=4800)
        self.assertFalse(gaps([t], [cw, gsm], t['hz'], 240000))
        self.assertTrue(gaps([t], [dict(gsm, baud=9600)], t['hz'], 240000))
        self.assertFalse(gaps([t], [], 435000000, 240000))
