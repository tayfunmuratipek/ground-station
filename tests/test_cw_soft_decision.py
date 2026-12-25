"""Regression tests for adaptive CW soft-decision recovery."""

import unittest
import numpy as np

from app import cw_soft_decision as cw


class CWSoftDecisionTests(unittest.TestCase):

    @staticmethod
    def generate_iq(text, wpm=16, snr_db=10, seed=20261226):
        rng = np.random.default_rng(seed)
        encode = {
            char: morse
            for morse, char in cw.MORSE.items()
        }

        unit = round(cw.RATE * 1.2 / wpm)
        parts = [np.zeros(30 * unit)]

        words = text.split()

        for wi, word in enumerate(words):
            if wi:
                parts.append(np.zeros(7 * unit))

            for ci, char in enumerate(word):
                if ci:
                    parts.append(np.zeros(3 * unit))

                for si, symbol in enumerate(encode[char]):
                    if si:
                        parts.append(np.zeros(unit))

                    parts.append(
                        np.ones(unit * (1 if symbol == "." else 3))
                    )

        parts.append(np.zeros(30 * unit))

        amplitude = np.concatenate(parts)

        noise = (
            rng.standard_normal(len(amplitude))
            + 1j * rng.standard_normal(len(amplitude))
        ) * np.sqrt(10 ** (-snr_db / 10) / 2)

        return (amplitude + noise).astype(np.complex64)

    @staticmethod
    def recover(iq):
        features = {
            bw: cw.raw_features(iq, bw)
            for bw in (25, 30, 35, 40)
        }

        duration = len(iq) / cw.RATE

        return {
            "V5": cw.recover_normalized(
                features, "adaptive_db", duration
            ),
            "V6": cw.recover_v6(features, duration),
        }

    def assert_reception(self, text, **kwargs):
        iq = self.generate_iq(text, **kwargs)

        for version, result in self.recover(iq).items():
            with self.subTest(version=version):
                self.assertIsNotNone(result)

                self.assertEqual(
                    "".join(result["text"].split()),
                    "".join(text.split()),
                )

                self.assertIs(result["verified"], False)

                previous = 0.0

                for char in result["characters"]:
                    self.assertGreaterEqual(
                        char["start"], previous
                    )

                    self.assertGreater(
                        char["end"], char["start"]
                    )

                    self.assertLessEqual(
                        char["end"], len(iq) / cw.RATE
                    )

                    previous = char["end"]

    def test_independent_callsign_and_hex(self):
        self.assert_reception(
            "CQ DE TEST123 89ABCDEF",
            seed=123456,
        )

    def test_repeated_transmissions(self):
        self.assert_reception(
            "TEST 123 TEST 123",
            seed=654321,
        )

    def test_14_wpm(self):
        self.assert_reception(
            "BEACON 0123456789",
            wpm=14,
            seed=14001,
        )

    def test_18_wpm(self):
        self.assert_reception(
            "SATELLITE ABCDEF",
            wpm=18,
            seed=18001,
        )

    def test_noise_only(self):
        for seed in (1001, 2002, 3003):
            rng = np.random.default_rng(seed)

            iq = (
                rng.standard_normal(cw.RATE * 20)
                + 1j * rng.standard_normal(cw.RATE * 20)
            ).astype(np.complex64)

            for version, result in self.recover(iq).items():
                with self.subTest(seed=seed, version=version):
                    self.assertIsNone(result)

    def test_silence_only(self):
        iq = np.zeros(cw.RATE * 10, dtype=np.complex64)

        for version, result in self.recover(iq).items():
            with self.subTest(version=version):
                self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
