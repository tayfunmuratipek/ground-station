import tempfile
import unittest
from pathlib import Path
import numpy as np
from app.meteor_merge import extract


class SampleRate1024(unittest.TestCase):
    def test_lrpt_extraction_preserves_tone_and_duration(self):
        rate = 1_024_000
        offset = 393_750
        tone = 12_000
        t = np.arange(rate + rate//2) / rate
        z = 20 * np.exp(2j*np.pi*(offset+tone)*t)
        raw = np.column_stack((z.real, z.imag)).astype('i1')
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d)/'raw.iq', Path(d)/'channel.s8'
            raw.tofile(src)
            extract(src, dst, offset, rate)
            out = np.fromfile(dst, dtype='i1').astype('f').view('F')
            self.assertEqual(len(out), 375_000)
            peak = np.argmax(abs(np.fft.fft(out[:250000])))
            self.assertLessEqual(abs(peak-tone), 2)
