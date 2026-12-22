import unittest

from app.message_verification import classify, enrich_message


class UnverifiedPublicationTests(unittest.TestCase):

    def message(self, protocol="SATYAML.U482C", **metadata):
        return {
            "decode_status": "decoded",
            "protocol": protocol,
            "payload_hex": "0102030405060708",
            "metadata": metadata,
        }

    def test_u482c_payload_eligible(self):
        result = classify(self.message())
        self.assertEqual(
            result["publication_status"],
            "unverified_eligible",
        )
        self.assertEqual(
            result["integrity_status"], "unknown"
        )

    def test_lilacsat_payload_eligible(self):
        result = classify(
            self.message("SATYAML.LILACSAT-1")
        )
        self.assertEqual(
            result["publication_status"],
            "unverified_eligible",
        )

    def test_raw_transport_eligible(self):
        result = classify(self.message(
            "SATYAML.LILACSAT-1",
            transport_analysis={
                "status": "raw_transport_chunk"
            },
        ))
        self.assertEqual(
            result["publication_status"],
            "raw_transport_eligible",
        )

    def test_crc_failure_rejected(self):
        result = classify(
            self.message(crc_valid=False)
        )
        self.assertEqual(
            result["publication_status"],
            "technical_only",
        )

    def test_empty_payload_rejected(self):
        msg = self.message()
        msg["payload_hex"] = ""
        self.assertEqual(
            classify(msg)["publication_status"],
            "technical_only",
        )

    def test_invalid_hex_rejected(self):
        msg = self.message()
        msg["payload_hex"] = "INVALID"
        self.assertEqual(
            classify(msg)["publication_status"],
            "technical_only",
        )

    def test_manual_quarantine_preserved(self):
        result = classify(self.message(
            verification={
                "publication_status": "technical_only",
                "review_reason": "Manual historical review",
            }
        ))
        self.assertEqual(
            result["publication_status"],
            "technical_only",
        )
        self.assertEqual(
            result["review_reason"],
            "Manual historical review",
        )

    def test_old_automatic_quarantine_released(self):
        result = classify(self.message(
            verification={
                "publication_status": "technical_only",
                "review_reasons": [
                    "u482c_integrity_identity_unverified"
                ],
                "reasons": [],
            }
        ))
        self.assertEqual(
            result["publication_status"],
            "unverified_eligible",
        )

    def test_previous_crc_failure_preserved(self):
        result = classify(self.message(
            verification={
                "publication_status": "technical_only",
                "review_reasons": [
                    "u482c_integrity_identity_unverified"
                ],
                "reasons": ["crc_failure"],
            }
        ))
        self.assertEqual(
            result["publication_status"],
            "technical_only",
        )

    def test_repeated_enrichment_stable(self):
        msg = self.message()
        for _ in range(3):
            msg = enrich_message(msg)

        self.assertEqual(
            msg["metadata"]["verification"]["publication_status"],
            "unverified_eligible",
        )

        self.assertIsNot(
            msg["metadata"].get("verified"), True
        )


if __name__ == "__main__":
    unittest.main()
