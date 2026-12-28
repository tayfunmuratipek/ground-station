import base64
import io
import tempfile
import unittest
import wave

from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.radio_modes import decode
from test_cw_continuous import make_pulses


class ContinuousCWIntegrationTests(unittest.TestCase):

    RATE = 8000
    START = "2026-12-25T16:17:04+00:00"
    FREQUENCY = 437505000

    TEXT = (
        "JS1YRU ORIGAMI2 81 80 7A 33 "
        "87 1E 05 76 7B 7C"
    )

    def make_iq(self, path, duration, starts):
        rate = self.RATE

        t = np.arange(rate * duration) / rate

        envelope = np.zeros(
            len(t), dtype=np.float32
        )

        for start in starts:
            for a, b in make_pulses(
                self.TEXT, start=start
            ):
                envelope[
                    round(a * rate):round(b * rate)
                ] = 1

        phase = (
            2 * np.pi
            * np.cumsum(300 + 0.08 * t)
            / rate
        )

        rng = np.random.default_rng(42)

        iq = (
            envelope * np.exp(1j * phase)
            + 0.1 * (
                rng.standard_normal(len(t))
                + 1j * rng.standard_normal(len(t))
            )
        )

        raw = np.empty(
            (len(t), 2), dtype=np.int8
        )

        raw[:, 0] = np.clip(
            np.round(iq.real * 70), -127, 127
        )

        raw[:, 1] = np.clip(
            np.round(iq.imag * 70), -127, 127
        )

        raw.tofile(path)

    @patch("app.cw_deepcw.recover_deepcw", return_value=None)
    def test_complete_recording_produces_one_message(self, _deepcw):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.s8"

            self.make_iq(
                path,
                duration=240,
                starts=[9.95, 85, 175],
            )

            messages = decode(
                "CW", path, self.RATE,
                self.START, self.FREQUENCY,
            )

        self.assertEqual(len(messages), 1)

        message = messages[0]
        metadata = message["metadata"]

        self.assertEqual(
            message["message_content"],
            " ".join([self.TEXT] * 3),
        )

        self.assertEqual(
            metadata["decoder_approach"],
            "cw_continuous",
        )

        self.assertTrue(
            metadata["continuous_recording"]
        )

        self.assertFalse(metadata["verified"])

        self.assertEqual(
            metadata["recording_duration_seconds"],
            240,
        )

        recovery = metadata["cw_recovery"]

        self.assertTrue(metadata["audio_trimmed"])

        self.assertAlmostEqual(
            metadata["audio_start_seconds"],
            recovery["start_seconds"] - 2,
            delta=1 / self.RATE,
        )

        self.assertAlmostEqual(
            metadata["audio_end_seconds"],
            recovery["end_seconds"] + 2,
            delta=1 / self.RATE,
        )

        self.assertAlmostEqual(
            metadata["audio_duration_seconds"],
            metadata["audio_end_seconds"]
            - metadata["audio_start_seconds"],
            delta=1 / self.RATE,
        )

        self.assertLess(
            metadata["audio_duration_seconds"],
            240,
        )

        self.assertGreater(
            metadata["audio_duration_seconds"],
            200,
        )

        data = base64.b64decode(
            metadata["satellite_media"]
        )

        with wave.open(io.BytesIO(data), "rb") as wav:
            self.assertAlmostEqual(
                wav.getnframes() / wav.getframerate(),
                metadata["audio_duration_seconds"],
                delta=1 / self.RATE,
            )

        self.assertNotIn(
            "tracking_times",
            metadata["cw_recovery"],
        )

        self.assertNotIn(
            "tracking_frequencies",
            metadata["cw_recovery"],
        )

    @patch("app.cw_deepcw.recover_deepcw", return_value=None)
    def test_short_recording_preserves_morse_wav(self, _deepcw):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.s8"

            self.make_iq(
                path,
                duration=60,
                starts=[9.95],
            )

            messages = decode(
                "CW", path, self.RATE,
                self.START, self.FREQUENCY,
            )

        self.assertEqual(len(messages), 1)

        metadata = messages[0]["metadata"]

        data = base64.b64decode(
            metadata["satellite_media"]
        )

        with wave.open(io.BytesIO(data), "rb") as wav:
            self.assertEqual(wav.getframerate(), 8000)
            self.assertEqual(wav.getnchannels(), 1)
            self.assertEqual(wav.getsampwidth(), 2)
            self.assertLess(wav.getnframes(), 480000)

            self.assertAlmostEqual(
                wav.getnframes() / 8000,
                metadata["audio_duration_seconds"],
                delta=1 / self.RATE,
            )

            self.assertTrue(metadata["audio_trimmed"])

    def test_long_recording_never_uses_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.s8"

            np.zeros(
                (self.RATE * 130, 2),
                dtype=np.int8,
            ).tofile(path)

            with (
                patch(
                    "app.cw_continuous.recover_continuous",
                    return_value=None,
                ),
                patch("app.cw_recovery.recover") as legacy,
                patch("app.radio_modes.cw_text") as envelope,
            ):
                messages = decode(
                    "CW", path, self.RATE,
                    self.START, self.FREQUENCY,
                )

            self.assertEqual(messages, [])
            legacy.assert_not_called()
            envelope.assert_not_called()

    @patch("app.cw_deepcw.recover_deepcw", return_value=None)
    def test_long_single_setting_noise_is_not_a_decoded_message(self, _deepcw):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.s8"
            np.zeros((self.RATE * 130, 2), dtype=np.int8).tofile(path)
            with patch("app.cw_continuous.recover_continuous", return_value={
                "text": "E E E E E E ? E E E",
                "agreement_sufficient": False,
            }), patch("app.cw_recovery.recover") as legacy:
                messages = decode("CW", path, self.RATE, self.START, self.FREQUENCY)
            self.assertEqual(messages, [])
            legacy.assert_not_called()

    def test_short_recording_retains_legacy_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.s8"

            np.zeros(
                (self.RATE * 10, 2),
                dtype=np.int8,
            ).tofile(path)

            with (
                patch(
                    "app.cw_continuous.recover_continuous",
                    return_value=None,
                ),
                patch(
                    "app.cw_recovery.recover",
                    return_value=None,
                ) as legacy,
                patch(
                    "app.radio_modes.cw_text",
                    return_value="TEST CW",
                ),
            ):
                messages = decode(
                    "CW", path, self.RATE,
                    self.START, self.FREQUENCY,
                )

            legacy.assert_called_once()

            self.assertEqual(
                messages[0]["message_content"],
                "TEST CW",
            )

            self.assertFalse(
                messages[0]["metadata"][
                    "continuous_recording"
                ]
            )


if __name__ == "__main__":
    unittest.main()
