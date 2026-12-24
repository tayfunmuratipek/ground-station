import base64
import io
import tempfile
import unittest
import wave

from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.extra_radio import Audio
from app.live_media import product_type


class AudioDecoderTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.iq = Path(self.temp.name) / "channel.s8"
        np.zeros((80000, 2), dtype=np.int8).tofile(self.iq)

        self.decoder = Audio(doppler_at=None)

        self.context = {
            "modulation": "FM",
            "capture_segment_id": 1,
            "norad_id": 7,
            "frequency_hz": 145800000,
        }

        t = np.arange(80000) / 8000
        self.audio = np.sin(2 * np.pi * 700 * t)

    def process(self):
        return self.decoder.process(
            self.iq,
            8000,
            "2026-12-24T12:00:00Z",
            self.context,
        )

    def test_noise_rejected(self):
        with patch(
            "app.extra_radio.audio",
            return_value=self.audio,
        ), patch(
            "app.audio_analysis.analyze_recordings",
            return_value=[{
                "classification": "noise",
                "publish_candidate": False,
                "verified": False,
            }],
        ):
            self.assertEqual(self.process(), [])

        self.assertEqual(
            self.context["_no_output"],
            "No meaningful audio detected",
        )

    def test_speech_candidate_contains_real_wav(self):
        with patch(
            "app.extra_radio.audio",
            return_value=self.audio,
        ), patch(
            "app.audio_analysis.analyze_recordings",
            return_value=[{
                "classification": "speech_candidate",
                "publish_candidate": True,
                "verified": False,
            }],
        ):
            records = self.process()

        self.assertEqual(len(records), 1)

        record = records[0]
        self.assertEqual(record["message_type"], "audio_candidate")

        meta = record["metadata"]
        self.assertFalse(meta["verified"])

        data = base64.b64decode(
            meta["satellite_media"], validate=True
        )

        self.assertEqual(product_type(data), "wav")

        with wave.open(io.BytesIO(data), "rb") as wav:
            self.assertEqual(wav.getframerate(), 8000)
            self.assertEqual(wav.getnchannels(), 1)
            self.assertEqual(wav.getsampwidth(), 2)
            self.assertEqual(wav.getnframes(), len(self.audio))

            pcm = np.frombuffer(
                wav.readframes(wav.getnframes()),
                dtype="<i2",
            )

        self.assertGreater(
            np.corrcoef(pcm, self.audio)[0, 1],
            0.999,
        )

    def test_ssb_prefers_morse(self):
        self.context["modulation"] = "SSB"

        speech = {
            "classification": "speech_candidate",
            "publish_candidate": True,
            "verified": False,
        }

        morse = {
            "classification": "morse_candidate",
            "publish_candidate": True,
            "verified": False,
            "cw_recovery": {
                "text": "AC5650DF",
                "morse": ".- -.-. ..... -.... ..... ----- -.. ..-.",
                "support_count": 7,
                "start_seconds": 2.0,
                "end_seconds": 6.0,
                "verified": False,
            },
        }

        with patch(
            "app.extra_radio.audio",
            return_value=self.audio,
        ), patch(
            "app.audio_analysis.analyze_recordings",
            side_effect=[[speech], [morse]],
        ):
            records = self.process()

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["message_type"], "morse_candidate")
        self.assertEqual(records[0]["message_content"], "AC5650DF")
        self.assertEqual(
            records[0]["metadata"]["audio_sideband"], "LSB"
        )

    def test_silent_channel(self):
        with patch(
            "app.extra_radio.audio",
            return_value=np.zeros(80000),
        ), patch(
            "app.audio_analysis.analyze_recordings",
        ) as analyze:
            self.assertEqual(self.process(), [])
            analyze.assert_not_called()


if __name__ == "__main__":
    unittest.main()
