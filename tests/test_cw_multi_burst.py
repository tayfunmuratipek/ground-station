import unittest

import numpy as np

from app.cw_recovery import MORSE, recover_all, recovered_audio


class CWMultiBurstTests(unittest.TestCase):
    rate = 8000
    dot = 0.08

    def encode(self, text):
        reverse = {v: k for k, v in MORSE.items()}
        parts = []

        def add(units, active=False):
            parts.append(
                np.full(
                    round(units * self.dot * self.rate),
                    float(active),
                )
            )

        for wi, word in enumerate(text.split()):
            if wi:
                add(7)

            for ci, char in enumerate(word):
                if ci:
                    add(3)

                for si, symbol in enumerate(reverse[char]):
                    if si:
                        add(1)

                    add(1 if symbol == "." else 3, True)

        return np.concatenate(parts)

    def check_messages(self, texts, gap):
        rate = self.rate
        rng = np.random.default_rng(42)
        parts = [np.zeros(rate * 3)]
        expected = []

        for index, text in enumerate(texts):
            if index:
                parts.append(np.zeros(round(rate * gap)))

            start = sum(map(len, parts)) / rate
            encoded = self.encode(text)
            parts.append(encoded)

            expected.append((
                text,
                start,
                start + len(encoded) / rate,
            ))

        parts.append(np.zeros(rate * 3))

        envelope = np.concatenate(parts)
        t = np.arange(len(envelope)) / rate

        iq = (
            envelope * np.exp(2j * np.pi * 710 * t)
            + 0.025 * (
                rng.normal(size=len(t))
                + 1j * rng.normal(size=len(t))
            )
        ).astype(np.complex64)

        results = recover_all(iq, rate)

        self.assertEqual(len(results), len(expected))

        for result, (text, start, end) in zip(
            results, expected
        ):
            self.assertEqual(result["text"], text)

            self.assertAlmostEqual(
                result["start_seconds"], start, delta=0.5
            )

            self.assertAlmostEqual(
                result["end_seconds"], end, delta=0.5
            )

            pcm = recovered_audio(iq, rate, result)

            self.assertAlmostEqual(
                len(pcm) / rate,
                end - start + 4,
                delta=0.5,
            )

    def test_two_different_messages(self):
        self.check_messages(
            ["AC5650DF", "9FDE85"], 15
        )

    def test_repeated_identical_message(self):
        self.check_messages(
            ["AC5650DF", "AC5650DF"], 15
        )

    def test_normal_word_gap(self):
        self.check_messages(
            ["CQ DE JS1YSD"], 0
        )

    def test_long_silence_between_messages(self):
        self.check_messages(
            ["AC5650DF", "9FDE85"], 30
        )


if __name__ == "__main__":
    unittest.main()
