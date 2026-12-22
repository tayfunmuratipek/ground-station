import unittest

from app.message_archive import normalize_message
from app.message_verification import classify, enrich_message


class ScienceBeaconVerificationTests(unittest.TestCase):

    def observation(self):
        return {
            "captured_at": "2026-12-22T14:01:31+00:00",
            "norad_id": 44349,
            "satellite_name": "FORMOSAT 7-1",
            "frequency_hz": 400900000,
            "decoder": "science_beacon",
            "decoder_version": "0.1.0",
            "protocol": "CW",
            "modulation": "CW",
            "message_type": "rf_beacon_observation",
            "message_content": "Ground station RF observation",
            "decode_status": "decoded",
            "metadata": {
                "verified": False,
                "measurement_source": "ground_station_rf",
                "rf_beacon_observation": {
                    "valid_observations": 476,
                    "doppler_residual_rms_hz": 4.13,
                    "calibrated_power": False,
                    "ionospheric_scintillation_verified": False,
                },
            },
        }

    def test_archive_without_packet_payload(self):
        message = normalize_message(self.observation())
        self.assertIsNone(message["payload_hex"])
        self.assertEqual(message["decode_status"], "decoded")

    def test_rf_observation_not_packet_failure(self):
        message = enrich_message(
            normalize_message(self.observation())
        )
        result = message["metadata"]["verification"]

        self.assertEqual(
            result["integrity_status"], "not_applicable"
        )
        self.assertEqual(
            result["frame_status"], "not_applicable"
        )
        self.assertEqual(
            result["science_status"], "unverified"
        )
        self.assertEqual(
            result["publication_status"], "technical_only"
        )
        self.assertNotIn(
            "decoder_verification_failed", result["reasons"]
        )

    def test_no_beacon_remains_partial(self):
        message = self.observation()
        message["decode_status"] = "partial"

        result = classify(message)

        self.assertEqual(
            result["frame_status"], "not_decoded"
        )
        self.assertEqual(
            result["publication_status"], "technical_only"
        )

    def test_existing_morse_verification_unchanged(self):
        message = self.observation()
        message["decoder"] = "cw"
        message["message_type"] = "morse_candidate"

        result = classify(message)

        self.assertIn(
            "decoder_verification_failed", result["reasons"]
        )
        self.assertEqual(
            result["publication_status"], "technical_only"
        )

    def test_existing_crc_failure_unchanged(self):
        message = self.observation()
        message["decoder"] = "gr-satellites"
        message["message_type"] = "kiss_frame"
        message["metadata"]["crc_valid"] = False

        result = classify(message)

        self.assertIn("crc_failed", result["reasons"])
        self.assertEqual(
            result["publication_status"], "technical_only"
        )


if __name__ == "__main__":
    unittest.main()
