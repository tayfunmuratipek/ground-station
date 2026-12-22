import unittest

from app.public_metadata import public_analysis


class UnverifiedPublicMetadataTests(unittest.TestCase):

    def metadata(self, status):
        return {
            "verification": {
                "publication_status": status,
            },
            "application_telemetry": {
                "decoded_text": "Experimental interpretation",
                "numeric_fields": {"temperature": 25},
            },
            "protocol_analysis": {
                "structure_valid": True,
            },
        }

    def test_unverified_analysis_blocked(self):
        self.assertEqual(
            public_analysis(self.metadata("unverified_eligible")),
            {},
        )

    def test_raw_transport_analysis_blocked(self):
        self.assertEqual(
            public_analysis(self.metadata("raw_transport_eligible")),
            {},
        )

    def test_quarantined_analysis_blocked(self):
        self.assertEqual(
            public_analysis(self.metadata("technical_only")),
            {},
        )

    def test_legacy_analysis_preserved(self):
        self.assertIn(
            "application_telemetry",
            public_analysis(self.metadata("legacy_eligible")),
        )


if __name__ == "__main__":
    unittest.main()
