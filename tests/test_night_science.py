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

    def test_signed_contrast(self):
        import numpy as np
        import tempfile
        from app.science_rf import contrast
        with tempfile.NamedTemporaryFile() as fp:
            t = np.arange(32768)
            x = np.random.default_rng(42).normal(0, 3, (len(t), 2))
            x[:, 0] += 60*np.cos(2*np.pi*t/12)
            x[:, 1] += 60*np.sin(2*np.pi*t/12)
            fp.write(x.astype('i1').tobytes())
            fp.flush()
            self.assertGreater(contrast(fp.name, 240000, 20000, False)['rf_median_db10'], 100)
            self.assertLess(contrast(fp.name, 240000, -26000, False)['rf_median_db10'], 0)
            self.assertEqual(contrast(fp.name, 240000, 0, True), {})

    def test_public_reason(self):
        from app.public_journal import job_reason
        row = dict(status='partial', decoder_name='sstv', last_error='Decoder returned no messages')
        self.assertIn('SSTV', job_reason(row))
        self.assertEqual(job_reason(dict(row, last_error='secret/path')), 'Processing error')

    def test_arica_baseband(self):
        import shutil, subprocess, tempfile, wave
        import numpy as np
        from pathlib import Path
        from app.frame_tools import direwolf
        if not (shutil.which("gen_packets") and Path("/usr/bin/atest").is_file()):
            self.skipTest("Dire Wolf tools unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)/"source.wav"
            subprocess.run(["gen_packets", "-B", "4800", "-g", "-r", "48000", "-o", str(src)],
                           check=True, capture_output=True)
            with wave.open(str(src)) as f:
                audio = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")
            phase = np.cumsum(audio.astype(float)*(2*np.pi*3000/48000/32768))
            iq = Path(tmp)/"test.i16"
            (20000*np.column_stack([np.cos(phase), np.sin(phase)])).astype("<i2").tofile(iq)
            frames = direwolf(iq, 48000, dict(symbol_rate=4800, modulation="GMSK"), 10)
            self.assertTrue(any(b"quick brown fox" in frame for frame in frames))

class CoverageTest(unittest.TestCase):
    def test_short_transmission_between_old_checks(self):
        import numpy as np
        import tempfile
        from app.science_rf import contrast
        with tempfile.NamedTemporaryFile() as fp:
            x=np.random.default_rng(1).normal(0,3,(2400000,2)).astype('i1')
            x[1200000:1340000,0] += (80*np.cos(2*np.pi*np.arange(140000)/12)).astype('i1')
            x[1200000:1340000,1] += (80*np.sin(2*np.pi*np.arange(140000)/12)).astype('i1')
            fp.write(x.tobytes())
            fp.flush()
            values=contrast(fp.name,240000,20000,False)
            self.assertEqual(values['rf_windows'],20)
            self.assertGreater(values['rf_peak_db10'],100)
            self.assertEqual(values['rf_checked_ms'],1365)
