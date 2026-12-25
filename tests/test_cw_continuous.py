import unittest

import numpy as np

from app.cw_recovery import MORSE

from app.cw_continuous import (
    decode_pulses,
    demodulate,
    estimate_dot,
    recover_continuous,
    recovered_continuous_audio,
)

REVERSE = {
    value: key for key, value in MORSE.items()
}


def make_pulses(text, dot=0.075, start=0.0):
    pulses = []
    time = start

    for index, character in enumerate(text):

        if character == " ":
            time += 4 * dot
            continue

        code = REVERSE[character]

        for symbol in code:
            duration = dot * (
                1 if symbol == "." else 3
            )

            pulses.append(
                (time, time + duration)
            )

            time += duration + dot

        time += 2 * dot

    return pulses


class ContinuousCWTests(unittest.TestCase):

    def test_preserve_repeated_messages(self):
        text = (
            "JS1YRU ORIGAMI2 81 80 7A 33 "
            "JS1YRU ORIGAMI2 81 80 7A 33"
        )

        pulses = make_pulses(text)

        result = decode_pulses(pulses, 0.075)

        self.assertEqual(result["text"], text)

    def test_character_crosses_block_boundary(self):
        pulses = make_pulses(
            "JS1YRU",
            start=9.95,
        )

        result = decode_pulses(pulses, 0.075)

        self.assertEqual(result["text"], "JS1YRU")

        first = result["characters"][0]

        self.assertLess(first["start_seconds"], 10)
        self.assertGreater(first["end_seconds"], 10)

    def test_unknown_character_does_not_remove_text(self):
        pulses = [
            (0.0, 0.15),
            (0.5, 0.575),
        ]

        result = decode_pulses(pulses, 0.075)

        self.assertEqual(
            result["text"].replace(" ", ""),
            "?E",
        )

    def test_recording_longer_than_120_seconds(self):
        text = "JS1YRU ORIGAMI2 81 80 7A 33"

        pulses = (
            make_pulses(text, start=1.0)
            + make_pulses(text, start=150.0)
        )

        dot, timing = estimate_dot(pulses)

        self.assertGreater(timing, 0.95)

        result = decode_pulses(pulses, dot)

        self.assertEqual(
            result["text"],
            text + " " + text,
        )

        self.assertGreater(
            result["characters"][-1]["end_seconds"],
            150,
        )

    def test_filter_state_across_blocks(self):
        rate = 8000

        t = np.arange(rate * 21) / rate

        iq = np.exp(
            2j * np.pi * 300 * t
        ).astype(np.complex64)

        track = (
            np.array([0.0, 21.0]),
            np.array([300.0, 300.0]),
        )

        output = demodulate(iq, rate, track)

        for boundary in (10, 20):
            part = output[
                boundary * rate - 100:
                boundary * rate + 100
            ]

            self.assertLess(
                np.max(np.abs(np.diff(part))),
                0.001,
            )

    def test_full_audio_duration(self):
        rate = 8000

        t = np.arange(rate * 130) / rate

        iq = np.exp(
            2j * np.pi * 300 * t
        ).astype(np.complex64)

        result = {
            "tracking_times": [0.0, 130.0],
            "tracking_frequencies": [300.0, 300.0],
            "bandwidth_hz": 100,
        }

        audio = recovered_continuous_audio(
            iq, rate, result
        )

        self.assertEqual(len(audio), len(iq))
        self.assertEqual(audio.dtype, np.dtype("<i2"))

    def test_silence_rejected(self):
        iq = np.zeros(
            8000 * 5,
            dtype=np.complex64,
        )

        self.assertIsNone(
            recover_continuous(iq, 8000)
        )


if __name__ == "__main__":
    unittest.main()
