import base64
import io
import json
import unittest
import wave

import numpy as np

from app.audio_verification import evidence
from app.message_verification import classify
from test_publication_final_verification import (
    FinalPublicationVerificationTests as QueueFixture,
)


class AudioPublicationTests(unittest.TestCase):

    def setUp(self):
        self.fixture = QueueFixture()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

        buffer = io.BytesIO()

        t = np.arange(24000) / 8000
        pcm = (10000 * np.sin(2 * np.pi * 700 * t)).astype("<i2")

        with wave.open(buffer, "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "NONE"))
            wav.writeframes(pcm.tobytes())

        self.message = {
            "decoder": "cw",
            "protocol": "CW",
            "norad_id": 68796,
            "decode_status": "decoded",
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

    def prepare(self):
        audio = evidence(self.message)
        verification = classify(self.message)

        self.assertIsNotNone(audio)

        queued = {
            "satellite": {"norad_id": self.message["norad_id"]},
            "decoder_name": self.message["decoder"],
            "protocol": self.message["protocol"],
            "decoded_message": audio["decoded_message"],
            "audio_classification": audio["classification"],
            "media": audio["media"],
            "_product": self.message["metadata"]["satellite_media"],
            "verification": verification,
            "observation": {
                "label": (
                    "Morse Code Candidate"
                    if audio["publication_status"] == "morse_eligible"
                    else "Audio Candidate"
                ),
                "science_value": 0,
                "quality": 0,
            },
        }

        return queued

    def insert(self, queued):
        with self.fixture.connect() as con:
            con.execute(
                """
                INSERT INTO messages
                (id, decode_status, protocol, metadata, decoder, norad_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    1,
                    self.message["decode_status"],
                    self.message["protocol"],
                    json.dumps(self.message["metadata"]),
                    self.message["decoder"],
                    self.message["norad_id"],
                ),
            )

            con.execute(
                "INSERT INTO public_publish_queue VALUES (?, ?, NULL)",
                (1, json.dumps(queued)),
            )

    def assert_rejected(self, queued):
        self.insert(queued)
        self.assertIsNone(self.fixture.queue.next_batch(100))
        self.assertEqual(self.fixture.queued_ids(), [])

    def test_valid_morse_accepted(self):
        self.insert(self.prepare())
        self.assertIsNotNone(self.fixture.queue.next_batch(100))

    def test_valid_audio_accepted(self):
        self.message.update(decoder="audio", protocol="AUDIO")

        meta = self.message["metadata"]
        del meta["cw_recovery"]

        meta["audio_analysis"] = {
            "classification": "speech_candidate",
            "publish_candidate": True,
            "verified": False,
        }

        self.insert(self.prepare())
        self.assertIsNotNone(self.fixture.queue.next_batch(100))

    def test_modified_morse_rejected(self):
        queued = self.prepare()
        queued["decoded_message"] = "WRONG"
        self.assert_rejected(queued)

    def test_modified_audio_rejected(self):
        queued = self.prepare()
        queued["_product"] = "AAAA"
        self.assert_rejected(queued)

    def test_missing_attachment_rejected(self):
        queued = self.prepare()
        del queued["media"]
        self.assert_rejected(queued)

    def test_wrong_satellite_rejected(self):
        queued = self.prepare()
        queued["satellite"]["norad_id"] = 36122
        self.assert_rejected(queued)

    def test_scientific_interpretation_rejected(self):
        queued = self.prepare()
        queued["observation"]["science_value"] = 100
        self.assert_rejected(queued)

    def test_false_verification_rejected(self):
        queued = self.prepare()
        queued["verification"]["publication_status"] = "legacy_eligible"
        self.assert_rejected(queued)

    def test_new_crc_failure_rejected(self):
        queued = self.prepare()
        self.message["metadata"]["crc_valid"] = False
        self.assert_rejected(queued)

    def test_new_quarantine_rejected(self):
        queued = self.prepare()
        self.message["metadata"]["verification"] = {
            "publication_status": "technical_only"
        }
        self.assert_rejected(queued)


if __name__ == "__main__":
    unittest.main()
