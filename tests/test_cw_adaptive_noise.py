import unittest

import numpy as np
from scipy.signal import butter, hilbert, sosfiltfilt

from app.cw_adaptive import burst_candidates


class AdaptiveCWNoiseTests(unittest.TestCase):
    def test_stationary_narrowband_noise_is_not_a_morse_burst(self):
        rate = 8000
        noise = np.random.default_rng(0).normal(size=rate * 5)
        narrow = sosfiltfilt(
            butter(4, [1775, 1825], btype="bandpass", fs=rate, output="sos"),
            noise,
        )
        self.assertEqual(
            burst_candidates(hilbert(narrow).astype(np.complex64), rate),
            [],
        )

    def test_keyed_carrier_remains_a_candidate(self):
        rate = 8000
        time = np.arange(rate * 5) / rate
        keyed = (np.floor(time / 0.1).astype(int) % 3) != 2
        signal = (keyed * np.exp(2j * np.pi * 700 * time)).astype(np.complex64)
        self.assertTrue(burst_candidates(signal, rate))
