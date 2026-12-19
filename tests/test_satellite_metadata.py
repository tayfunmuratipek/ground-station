import unittest

from app.public_metadata import satellite_identity_metadata


class SatelliteMetadataTest(unittest.TestCase):

    def setUp(self):
        self.catalog = {
            "55012": {
                "aliases": ["CONNECTA T1.2"],
                "type": "IoT communications",
                "operator": "Plan-S",
                "sources": ["https://plan.space/"],
            }
        }

    def test_exact_identity(self):
        result = satellite_identity_metadata(
            self.catalog, 55012, "CONNECTA T1.2"
        )

        self.assertEqual(result["operator"], "Plan-S")
        self.assertEqual(result["type"], "IoT communications")
        self.assertEqual(
            result["metadata_sources"],
            ["https://plan.space/"],
        )

    def test_normalized_alias(self):
        result = satellite_identity_metadata(
            self.catalog, 55012, "Connecta T1-2"
        )

        self.assertEqual(result["operator"], "Plan-S")

    def test_unknown_norad(self):
        self.assertEqual(
            satellite_identity_metadata(
                self.catalog, 99999, "CONNECTA T1.2"
            ),
            {},
        )

    def test_conflicting_identity(self):
        self.assertEqual(
            satellite_identity_metadata(
                self.catalog, 55012, "OTHER SATELLITE"
            ),
            {},
        )

    def test_missing_name(self):
        self.assertEqual(
            satellite_identity_metadata(
                self.catalog, 55012, None
            ),
            {},
        )

    def test_greencube_conflict(self):
        catalog = {
            "53109": {
                "aliases": ["MTCUBE 2"],
                "operator": "Example",
            }
        }

        self.assertEqual(
            satellite_identity_metadata(
                catalog, 53109, "GREENCUBE (IO-117)"
            ),
            {},
        )


if __name__ == "__main__":
    unittest.main()
