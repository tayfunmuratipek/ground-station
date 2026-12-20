import unittest

from app.message_verification import classify, enrich_message


def message(**metadata):
    return {
        "decode_status": "decoded",
        "protocol": "AX25",
        "metadata": metadata,
    }


class VerificationTests(unittest.TestCase):

    def test_missing_crc_is_unknown(self):
        result = classify(message())
        self.assertEqual(result["integrity_status"], "unknown")

    def test_crc_success(self):
        result = classify(message(crc_valid=True))
        self.assertEqual(result["integrity_status"], "crc_verified")
        self.assertEqual(result["identity_status"], "unverified")
        self.assertEqual(result["science_status"], "unverified")

    def test_crc_failure(self):
        msg = enrich_message(message(crc_valid=False))
        self.assertFalse(msg["metadata"]["verified"])

    def test_conflicting_crc(self):
        result = classify(message(crc_valid=True, crc_ok=False))
        self.assertEqual(result["integrity_status"], "failed")

    def test_invalid_ax25(self):
        msg = enrich_message(message(
            protocol_analysis={"structure_valid": False}
        ))
        self.assertFalse(msg["metadata"]["verified"])

    def test_valid_ax25_is_not_crc_proof(self):
        result = classify(message(
            protocol_analysis={"structure_valid": True}
        ))
        self.assertEqual(result["structure_status"], "valid")
        self.assertEqual(result["integrity_status"], "unknown")

    def test_identity_mismatch(self):
        result = classify(message(
            crc_valid=True,
            application_telemetry={"identity_status": "mismatch"},
        ))
        self.assertEqual(result["publication_status"], "technical_only")

    def test_identity_consistency(self):
        result = classify(message(
            application_telemetry={"identity_status": "consistent"},
        ))
        self.assertEqual(result["identity_status"], "consistent")

    def test_connecta_text(self):
        result = classify(message(
            protocol_analysis={
                "structure_valid": True,
                "decoded_text": "ISTIKBAL GOKLERDEDIR!",
            }
        ))
        self.assertEqual(result["payload_status"], "text_interpreted")

    def test_funcube_experimental(self):
        result = classify(message(
            application_telemetry={
                "decoder": "funcube_1",
                "science_payload_verified": False,
            }
        ))
        self.assertEqual(result["payload_status"], "experimental")
        self.assertEqual(result["science_status"], "unverified")

    def test_previous_rejection_preserved(self):
        msg = enrich_message(message(verified=False))
        self.assertFalse(msg["metadata"]["verified"])

    def test_partial(self):
        msg = message()
        msg["decode_status"] = "partial"
        result = classify(msg)
        self.assertEqual(result["publication_status"], "technical_only")

    def test_no_invented_crc(self):
        msg = enrich_message(message())
        self.assertNotIn("crc_valid", msg["metadata"])
        self.assertNotIn("verified", msg["metadata"])


if __name__ == "__main__":
    unittest.main()
