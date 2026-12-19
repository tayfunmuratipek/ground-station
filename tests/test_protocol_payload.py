import unittest

from app.protocol_payload import parse_ax25


class ProtocolPayloadTests(unittest.TestCase):

    def test_connecta_text(self):
        frame = bytes.fromhex(
            "A098829CA662E0869E9CA86264E103F0"
            "495354494B42414C20474F4B4C4552444544495221"
            "204D555354414641204B454D414C204154415455524B00"
        )

        result = parse_ax25(frame)

        self.assertTrue(result["structure_valid"])
        self.assertEqual(result["source"]["callsign"], "CONT12")
        self.assertEqual(result["destination"]["callsign"], "PLANS1")
        self.assertEqual(result["frame_type"], "UI")
        self.assertEqual(result["header_bytes"], 16)
        self.assertEqual(result["information_bytes"], 44)
        self.assertEqual(result["content_type"], "text")
        self.assertEqual(
            result["decoded_text"],
            "ISTIKBAL GOKLERDEDIR! MUSTAFA KEMAL ATATURK"
        )

    def test_invalid_norbi(self):
        self.assertFalse(
            parse_ax25(bytes.fromhex("801C"))["structure_valid"]
        )

    def test_invalid_greencube(self):
        self.assertFalse(
            parse_ax25(bytes.fromhex(
                "B8315EE56942919424842182471BCBAC"
            ))["structure_valid"]
        )

    def test_binary_payload(self):
        frame = bytes.fromhex(
            "A098829CA662E0869E9CA86264E103F0010087046900"
        )

        result = parse_ax25(frame)

        self.assertTrue(result["structure_valid"])
        self.assertEqual(result["content_type"], "binary")
        self.assertEqual(result["information_hex"], "010087046900")
        self.assertNotIn("decoded_text", result)
