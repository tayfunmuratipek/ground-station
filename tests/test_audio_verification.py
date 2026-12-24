import base64
import copy
import io
import unittest
import wave

import numpy as np

from app.message_verification import classify, enrich_message


class AudioVerificationTests(unittest.TestCase):

    def setUp(self):
        buffer = io.BytesIO()
        t = np.arange(24000) / 8000
        pcm = (10000 * np.sin(2 * np.pi * 700 * t)).astype("<i2")

        with wave.open(buffer, "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "NONE"))
            wav.writeframes(pcm.tobytes())

        self.message = {
            "decoder": "cw",
            "protocol": "CW",
            "decode_status": "decoded",
            "message_type": "morse_candidate",
            "message_content": "AC5650DF",
            "metadata": {
                "verified": False,
                "audio_source": "received_iq",
                "satellite_media": base64.b64encode(
                    buffer.getvalue()
                ).decode("ascii"),
                "cw_recovery": {
                    "text": "AC5650DF",
                    "verified": False,
                    "partial": True,
                    "support_count": 9,
                    "parameter_variants": 6,
                    "timing": .92,
                },
            },
        }

    def status(self, message=None):
        return classify(
            self.message if message is None else message
        )["publication_status"]

    def test_morse_eligible(self):
        self.assertEqual(self.status(), "morse_eligible")

    def test_enrichment_stable(self):
        enrich_message(self.message)
        enrich_message(self.message)

        self.assertEqual(self.status(), "morse_eligible")
        self.assertFalse(self.message["metadata"]["verified"])

    def test_missing_wav(self):
        del self.message["metadata"]["satellite_media"]
        self.assertEqual(self.status(), "technical_only")

    def test_invalid_wav(self):
        self.message["metadata"]["satellite_media"] = "AAAA"
        self.assertEqual(self.status(), "technical_only")

    def test_text_mismatch(self):
        self.message["message_content"] = "WRONG"
        self.assertEqual(self.status(), "technical_only")

    def test_insufficient_support(self):
        self.message["metadata"]["cw_recovery"]["support_count"] = 1
        self.assertEqual(self.status(), "technical_only")

    def test_confirmed_failures(self):
        for failure in (
            {"crc_valid": False},
            {"crc_ok": False},
            {"protocol_analysis": {"structure_valid": False}},
            {"application_telemetry": {"identity_status": "mismatch"}},
            {"verification": {"publication_status": "technical_only"}},
        ):
            with self.subTest(failure=failure):
                message = copy.deepcopy(self.message)
                message["metadata"].update(failure)
                self.assertEqual(self.status(message), "technical_only")

    def test_legacy_cw_without_audio(self):
        self.message["metadata"] = {"verified": False}
        self.assertEqual(self.status(), "technical_only")

    def test_audio_candidates(self):
        self.message.update(
            decoder="audio",
            protocol="AUDIO",
            message_type="audio_candidate",
        )

        meta = self.message["metadata"]
        del meta["cw_recovery"]

        for kind, content in (
            ("speech_candidate", "Possible voice transmission"),
            ("modulated_signal_candidate", "Modulated audio signal"),
        ):
            with self.subTest(kind=kind):
                self.message["message_content"] = content

                meta["audio_analysis"] = {
                    "classification": kind,
                    "publish_candidate": True,
                    "verified": False,
                }

                self.assertEqual(self.status(), "audio_eligible")

    def test_noise_not_eligible(self):
        self.message.update(decoder="audio", protocol="AUDIO")

        meta = self.message["metadata"]
        del meta["cw_recovery"]

        meta["audio_analysis"] = {
            "classification": "noise",
            "publish_candidate": True,
            "verified": False,
        }

        self.assertEqual(self.status(), "technical_only")


if __name__ == "__main__":
    unittest.main()
