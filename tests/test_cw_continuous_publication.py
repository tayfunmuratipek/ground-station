import base64
import copy
import io
import unittest
import wave

from app.audio_verification import evidence
from app.message_verification import classify
from app.public_publish import publication_attachment


def make_message(duration=600, continuous=True):
    buffer = io.BytesIO()

    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "NONE"))
        wav.writeframes(bytes(duration * 8000 * 2))

    text = "JS1YRU ORIGAMI2 81 80 7A 33"

    if continuous:
        text = " ".join([text] * 20)

    recovery = {
        "text": text,
        "verified": False,
        "partial": True,
        "support_count": 3,
        "parameter_variants": 3,
        "timing": .95,
    }

    metadata = {
        "verified": False,
        "audio_source": "received_iq",
        "satellite_media": base64.b64encode(
            buffer.getvalue()
        ).decode("ascii"),
        "cw_recovery": recovery,
    }

    if continuous:
        metadata.update({
            "decoder_approach": "cw_continuous",
            "continuous_recording": True,
        })

        recovery.update({
            "recovery_method": "continuous_carrier",
            "agreement_scope": "complete_recording",
            "agreement_sufficient": True,
            "validity": 1.0,
            "agreement_parameters": [
                {"bandwidth_hz": bw, "threshold": 3.0}
                for bw in (70, 100, 150)
            ],
        })

    return {
        "decoder": "cw",
        "protocol": "CW",
        "norad_id": 68795,
        "decode_status": "decoded",
        "message_type": "morse_candidate",
        "message_content": text,
        "metadata": metadata,
    }


class ContinuousCWPublicationTests(unittest.TestCase):

    def test_long_recording_eligible(self):
        message = make_message()

        result = evidence(message)

        self.assertIsNotNone(result)
        self.assertEqual(
            result["decoded_message"],
            message["message_content"],
        )

        self.assertGreater(
            len(result["decoded_message"]), 256
        )

        self.assertGreater(
            result["media"][0]["size_bytes"],
            4 * 1024**2,
        )

        verification = classify(message)

        self.assertEqual(
            verification["publication_status"],
            "morse_eligible",
        )

        self.assertEqual(
            verification["review_status"],
            "unverified",
        )

        self.assertFalse(message["metadata"]["verified"])

    def test_twenty_minute_recording(self):
        self.assertIsNotNone(
            evidence(make_message(1200))
        )

    def test_duration_limit(self):
        self.assertIsNone(
            evidence(make_message(1201))
        )

    def test_legacy_duration_limit_unchanged(self):
        self.assertIsNone(
            evidence(make_message(121, continuous=False))
        )

    def test_legacy_short_recording_unchanged(self):
        self.assertIsNotNone(
            evidence(make_message(3, continuous=False))
        )

    def test_insufficient_agreement(self):
        message = make_message(3)

        message["metadata"]["cw_recovery"][
            "agreement_sufficient"
        ] = False

        self.assertIsNone(evidence(message))

    def test_duplicate_parameters_rejected(self):
        message = make_message(3)

        recovery = message["metadata"]["cw_recovery"]

        recovery["agreement_parameters"] = [
            {"bandwidth_hz": 70, "threshold": 3.0}
            for _ in range(3)
        ]

        self.assertIsNone(evidence(message))

    def test_unknown_character_rejected(self):
        message = make_message(3)

        message["message_content"] += "?"

        message["metadata"]["cw_recovery"]["text"] = (
            message["message_content"]
        )

        self.assertIsNone(evidence(message))

    def test_crc_failure_not_overridden(self):
        message = make_message(3)
        message["metadata"]["crc_valid"] = False

        self.assertEqual(
            classify(message)["publication_status"],
            "technical_only",
        )

    def test_publication_attachment(self):
        message = make_message()
        audio = evidence(message)

        public = {
            "decoder_name": "cw",
            "protocol": "CW",
            "audio_classification": audio["classification"],
            "verification": classify(message),
        }

        data = base64.b64decode(
            message["metadata"]["satellite_media"]
        )

        self.assertEqual(
            publication_attachment(data, public),
            audio["media"][0],
        )

        for key, value in (
            ("decoder_name", "audio"),
            ("protocol", "AUDIO"),
            ("audio_classification", "speech_candidate"),
        ):
            with self.subTest(key=key):
                invalid = copy.deepcopy(public)
                invalid[key] = value

                with self.assertRaises(ValueError):
                    publication_attachment(data, invalid)


if __name__ == "__main__":
    unittest.main()
