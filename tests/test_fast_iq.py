import unittest
from unittest.mock import patch
import numpy as np
from app.iq_channelizer import IQChannelizer
from app.iq_fast import library


class FastChannel(unittest.TestCase):
    def test_optional(self):
        channel = IQChannelizer(2000000, -58000, 2500, 250)
        with patch("app.iq_fast.library", return_value=None):
            self.assertEqual(b"".join(channel.convert_chunks([bytes(1024)])),
                             b"".join(channel._fft_chunks([bytes(1024)])))

    @unittest.skipUnless(library(), "Pi acceleration not built")
    def test_compare(self):
        data = np.random.default_rng(42).integers(-128,128,400006,dtype=np.int8).tobytes()
        for bw, dec in ((2500,250),(40000,20),(125000,8),(16000,40),(150000,10),(38400,40)):
            for points in (None, [[0,7500],[.04551,-100],[.1,-500],[.11,-650]]):
                channel = IQChannelizer(2000000, -393750, bw, dec, points)
                ref = b''.join(channel._fft_chunks([data]))
                parts = (data[i:i+9838] for i in range(0,len(data),9838))
                fast = b''.join(channel.convert_chunks(parts))
                self.assertEqual(len(fast),len(ref))
                np.testing.assert_allclose(np.frombuffer(fast,'i1').astype(float),
                                           np.frombuffer(ref,'i1'),atol=1,rtol=0)
