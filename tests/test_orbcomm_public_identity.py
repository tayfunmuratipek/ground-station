import unittest

from app.public_export import matched_orbcomm_identity


class TestOrbcommPublicIdentity(unittest.TestCase):
    def test_confirmed_rf_id_target_and_channel(self):
        cases = (
            ("0x1C", 41183, 137287500, "ORBCOMM FM118"),
            ("0x26", 41187, 137460000, "ORBCOMM FM108"),
            ("0x28", 41182, 137287500, "ORBCOMM FM110"),
            ("0x2A", 41184, 137662500, "ORBCOMM FM112"),
            ("0x2B", 41185, 137800000, "ORBCOMM FM113"),
            ("0x2E", 41189, 137800000, "ORBCOMM FM116"),
            ("0x2F", 41188, 137712500, "ORBCOMM FM117"),
        )
        for rf_id, norad, frequency, name in cases:
            with self.subTest(rf_id=rf_id):
                self.assertEqual(
                    matched_orbcomm_identity(rf_id, norad, frequency),
                    {"name": name, "norad_id": norad},
                )
                self.assertIsNone(matched_orbcomm_identity(rf_id, 41179, frequency))
                self.assertIsNone(matched_orbcomm_identity(rf_id, norad, 137100000))
        self.assertIsNone(matched_orbcomm_identity("0x2C", 41187, 137460000))
