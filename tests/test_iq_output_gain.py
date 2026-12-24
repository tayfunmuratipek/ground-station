import unittest

import numpy as np

from app.iq_channelizer import IQChannelizer
from app.iq_fast import library, convert


class IQOutputGainTests(unittest.TestCase):

    def test_default_gain_unchanged(self):
        raw = np.random.default_rng(42).integers(
            -128, 128, 400006, dtype=np.int8
        ).tobytes()

        default = IQChannelizer(2000000, 0, 6000, 250)
        explicit = IQChannelizer(
            2000000, 0, 6000, 250, output_gain=1
        )

        self.assertEqual(
            b"".join(default._fft_chunks([raw])),
            b"".join(explicit._fft_chunks([raw])),
        )

    def test_invalid_gain(self):
        for gain in (0, -1, float("nan"), float("inf")):
            with self.subTest(gain=gain):
                with self.assertRaises(ValueError):
                    IQChannelizer(
                        2000000, 0, 6000, 250,
                        output_gain=gain,
                    )

    def test_weak_signal_quantization(self):
        raw = np.random.default_rng(42).integers(
            -8, 9, 400000, dtype=np.int8
        ).tobytes()

        outputs = []

        for gain in (1, 16):
            channel = IQChannelizer(
                2000000, 0, 6000, 250,
                output_gain=gain,
            )

            result = np.frombuffer(
                b"".join(channel._fft_chunks([raw])),
                dtype=np.int8,
            ).reshape(-1, 2)

            outputs.append(result)

        zeros = [
            np.mean(np.all(result == 0, axis=1))
            for result in outputs
        ]

        self.assertLess(zeros[1], zeros[0] / 4)

        self.assertLess(
            np.max(np.abs(outputs[1].astype(int))),
            127,
        )

    def test_clipping_does_not_wrap(self):
        raw = np.tile(
            np.array([100, -100], dtype=np.int8),
            20000,
        ).tobytes()

        channel = IQChannelizer(
            96000, 0, 6000, 12,
            output_gain=16,
        )

        result = np.frombuffer(
            b"".join(channel._fft_chunks([raw])),
            dtype=np.int8,
        ).reshape(-1, 2)

        np.testing.assert_array_equal(
            result[100:-100, 0], 127
        )

        np.testing.assert_array_equal(
            result[100:-100, 1], -128
        )

    @unittest.skipUnless(library(), "Native library unavailable")
    def test_native_gain_equivalence(self):
        raw = np.random.default_rng(42).integers(
            -128, 128, 400006, dtype=np.int8
        ).tobytes()

        for gain in (1, 8, 16, 32):
            for track in (
                None,
                [[0, 7500], [.04551, -100],
                 [.1, -500], [.11, -650]],
            ):
                with self.subTest(gain=gain, track=track):
                    channel = IQChannelizer(
                        2000000, -393750, 6000, 250,
                        doppler_track=track,
                        output_gain=gain,
                    )

                    fft = np.frombuffer(
                        b"".join(channel._fft_chunks([raw])),
                        dtype=np.int8,
                    ).astype(float)

                    parts = (
                        raw[i:i+9838]
                        for i in range(0, len(raw), 9838)
                    )

                    native = np.frombuffer(
                        b"".join(
                            convert(channel, parts, library())
                        ),
                        dtype=np.int8,
                    ).astype(float)

                    self.assertEqual(len(native), len(fft))

                    np.testing.assert_allclose(
                        native, fft, atol=1, rtol=0
                    )


if __name__ == "__main__":
    unittest.main()
