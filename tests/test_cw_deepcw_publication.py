import base64
import io
import unittest
import wave

from app.audio_verification import evidence
from app.message_verification import classify


def make_message(
    text="QCQ DE JS1YSD ARICA2",
    norad_id=68796,
    duration=45,
):
    buffer = io.BytesIO()

    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "NONE"))
        wav.writeframes(b"\x00\x01" * (8000 * duration))

    return {
        "decoder": "cw",
        "protocol": "CW",
        "norad_id": norad_id,
        "message_type": "morse_candidate",
        "decode_status": "decoded",
        "message_content": text,
        "metadata": {
            "verified": False,
            "decoder_approach": "cw_deepcw",
            "continuous_recording": True,
            "audio_source": "received_iq",
            "satellite_media": base64.b64encode(
                buffer.getvalue()
            ).decode(),
            "cw_recovery": {
                "text": text,
                "model": "DeepCW-narrow",
                "recovery_method": "deepcw_narrow",
                "verified": False,
                "partial": True,
                "agreement_sufficient": False,
                "decoder_agreement": False,
            },
        },
    }


class DeepCWPublicationTests(unittest.TestCase):

    def test_arica_identity(self):
        message = make_message()
        result = evidence(message)

        self.assertIsNotNone(result)
        self.assertEqual(
            result["publication_status"],
            "morse_eligible",
        )

        self.assertEqual(
            classify(message)["review_status"],
            "unverified",
        )

    def test_origami_identity(self):
        self.assertIsNotNone(evidence(make_message(
            "CQ DE JS1YRU ORIGAMI2",
            68795,
        )))

    def test_wrong_satellite(self):
        self.assertIsNone(evidence(make_message(
            norad_id=68795,
        )))

    def test_unknown_satellite(self):
        self.assertIsNone(evidence(make_message(
            norad_id=12345,
        )))

    def test_general_lasarsat_identity(self):
        message = make_message(
            "DE OK0LSR BT 73 FROM LASARSAT AR DE OK0LSR BT U1061214R4T24P",
            norad_id=12345,
        )
        message["satellite_name"] = "LASARSAT"
        self.assertIsNotNone(evidence(message))
        self.assertEqual(
            classify(message)["review_status"],
            "unverified",
        )

    def test_general_cas2t_identity(self):
        message = make_message(
            "CAMSAT CAS2T FT FNTKS T DEDE",
            norad_id=12346,
        )
        message["satellite_name"] = "CAS-2T & KS-1Q"
        self.assertIsNotNone(evidence(message))

    def test_general_wrong_identity(self):
        message = make_message(
            "DE OK0LSR BT 73 FROM LASARSAT",
            norad_id=12345,
        )
        message["satellite_name"] = "SWISSCUBE"
        self.assertIsNone(evidence(message))

    def test_general_noise_rejected(self):
        message = make_message(
            "ETET TTT EEE MME",
            norad_id=12345,
        )
        message["satellite_name"] = "LASARSAT"
        self.assertIsNone(evidence(message))

    def test_noise_rejected(self):
        self.assertIsNone(evidence(make_message(
            "ETET TTT EEE MME",
        )))

    def test_unaligned_telemetry_rejected(self):
        self.assertIsNone(evidence(make_message(
            "FDE859CEC0C4J",
        )))

    def test_partial_identity_rejected(self):
        self.assertIsNone(evidence(make_message(
            "DE JS1YSD",
        )))

    def test_false_identity_prefix_rejected(self):
        self.assertIsNone(evidence(make_message(
            "XJS1YSD ARICA2",
        )))

    def test_unknown_character_rejected(self):
        self.assertIsNone(evidence(make_message(
            "CQ DE JS1YSD ARICA2 ?",
        )))

    def test_text_mismatch(self):
        message = make_message()
        message["message_content"] = "OTHER TEXT"

        self.assertIsNone(evidence(message))

    def test_missing_audio(self):
        message = make_message()
        del message["metadata"]["satellite_media"]

        self.assertIsNone(evidence(message))

    def test_invalid_audio(self):
        message = make_message()
        message["metadata"]["satellite_media"] = "AAAA"

        self.assertIsNone(evidence(message))

    def test_long_recording(self):
        self.assertIsNotNone(evidence(make_message(
            duration=600,
        )))

    def test_crc_failure_not_overridden(self):
        message = make_message()
        message["metadata"]["crc_valid"] = False

        self.assertEqual(
            classify(message)["publication_status"],
            "technical_only",
        )


if __name__ == "__main__":
    unittest.main()
