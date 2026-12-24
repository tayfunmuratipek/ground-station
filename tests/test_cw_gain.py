import unittest
import numpy as np

from app.cw_gain import quantize_cw
from app.iq_channelizer import IQChannelizer
from app.iq_fast import library, convert


class CWGainTests(unittest.TestCase):

    def test_weak_signal(self):
        samples = np.array(
            [0.125, -0.25, 0.5, -0.75],
            dtype="<f4",
        )

        data, gain = quantize_cw(samples.tobytes())

        self.assertEqual(gain, 16)

        np.testing.assert_array_equal(
            np.frombuffer(data, dtype=np.int8),
            [2, -4, 8, -12],
        )

    def test_strong_signal_without_clipping(self):
        samples = np.array(
            [100, -100, 50, -50, 0.5, -0.5],
            dtype="<f4",
        )

        data, gain = quantize_cw(samples.tobytes())

        self.assertAlmostEqual(gain, 1.2)

        np.testing.assert_array_equal(
            np.frombuffer(data, dtype=np.int8),
            [120, -120, 60, -60, 1, -1],
        )

    def test_silence(self):
        data, gain = quantize_cw(bytes(8000))
        self.assertEqual(gain, 16)
        self.assertEqual(data, bytes(2000))

    def test_invalid_input(self):
        for samples in ([1], [float("nan"), 0],
                        [float("inf"), 0]):
            with self.assertRaises(ValueError):
                quantize_cw(
                    np.array(samples, dtype="<f4").tobytes()
                )

    @unittest.skipUnless(library(), "Native library unavailable")
    def test_float_native_equivalence(self):
        raw = np.random.default_rng(42).integers(
            -128, 128, 400006, dtype=np.int8
        ).tobytes()

        channel = IQChannelizer(
            2000000, -393750, 6000, 250,
            output_gain=None,
        )

        fft = np.frombuffer(
            b"".join(channel._fft_chunks([raw])),
            dtype="<f4",
        )

        native = np.frombuffer(
            b"".join(convert(channel, [raw], library())),
            dtype="<f4",
        )

        np.testing.assert_allclose(
            native, fft, atol=0.001, rtol=0
        )


if __name__ == "__main__":
    unittest.main()
