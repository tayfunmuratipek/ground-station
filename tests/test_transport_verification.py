import unittest

from app.message_verification import classify, enrich_message


def message(protocol, **metadata):
    return {
        "decode_status": "decoded",
        "protocol": protocol,
        "metadata": metadata,
    }


class TransportVerificationTests(unittest.TestCase):

    def test_lilacsat_fragment_quarantined(self):
        msg = enrich_message(message("SATYAML.LILACSAT-1"))
        meta = msg["metadata"]

        self.assertEqual(
            meta["verification"]["publication_status"],
            "technical_only",
        )
        self.assertNotIn("verified", meta)

    def test_u482c_quarantined(self):
        msg = enrich_message(message("SATYAML.U482C"))
        meta = msg["metadata"]

        self.assertEqual(
            meta["verification"]["publication_status"],
            "technical_only",
        )
        self.assertEqual(
            meta["verification"]["integrity_status"],
            "unknown",
        )
        self.assertNotIn("verified", meta)

    def test_u482c_crc_alone_insufficient(self):
        result = classify(message(
            "SATYAML.U482C",
            crc_valid=True,
        ))

        self.assertEqual(
            result["integrity_status"],
            "crc_verified",
        )
        self.assertEqual(
            result["publication_status"],
            "technical_only",
        )

    def test_generic_csp_parser_not_proof(self):
        result = classify(message(
            "SATYAML.U482C",
            satellite_measurements={"value": 123},
        ))

        self.assertEqual(
            result["publication_status"],
            "technical_only",
        )

    def test_existing_quarantine_preserved(self):
        msg = enrich_message(message(
            "OTHER",
            verification={
                "publication_status": "technical_only",
                "review_status": "unverified",
                "review_reason": "Manual historical review",
            },
        ))

        result = msg["metadata"]["verification"]

        self.assertEqual(
            result["publication_status"],
            "technical_only",
        )
        self.assertEqual(
            result["review_reason"],
            "Manual historical review",
        )
        self.assertNotIn("verified", msg["metadata"])

    def test_quarantine_survives_repeated_enrichment(self):
        msg = message("SATYAML.LILACSAT-1")

        for _ in range(3):
            msg = enrich_message(msg)

        self.assertEqual(
            msg["metadata"]["verification"]["publication_status"],
            "technical_only",
        )
        self.assertNotIn("verified", msg["metadata"])

    def test_confirmed_crc_failure_still_rejected(self):
        msg = enrich_message(message(
            "SATYAML.U482C",
            crc_valid=False,
        ))

        self.assertIs(msg["metadata"]["verified"], False)

    def test_connecta_not_affected(self):
        result = classify(message(
            "AX25",
            protocol_analysis={
                "structure_valid": True,
                "decoded_text": "ISTIKBAL GOKLERDEDIR!",
            },
        ))

        self.assertEqual(
            result["publication_status"],
            "legacy_eligible",
        )

    def test_funcube_not_affected(self):
        result = classify(message(
            "SATYAML.AO40",
            application_telemetry={
                "decoder": "funcube_1",
                "science_payload_verified": False,
            },
        ))

        self.assertEqual(
            result["publication_status"],
            "legacy_eligible",
        )

    def test_lora_not_affected(self):
        result = classify(message(
            "LORA",
            crc_valid=True,
            application_telemetry={
                "identity_status": "consistent",
            },
        ))

        self.assertEqual(
            result["publication_status"],
            "legacy_eligible",
        )

    def test_protocol_case_normalized(self):
        result = classify(message("satyaml.u482c"))

        self.assertEqual(
            result["publication_status"],
            "technical_only",
        )


if __name__ == "__main__":
    unittest.main()
