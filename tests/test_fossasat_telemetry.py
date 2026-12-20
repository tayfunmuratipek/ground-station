import unittest

from app.fossasat_telemetry import parse, enrich_message
from app.public_metadata import public_analysis


SHORT = "464F303138044ABD276BFFFFC9090000"

LONG = (
    "464F303231036434276B030784001A7391A1B51CE9D23832268478050C"
    "00005515597758CD6E410180001A6ACB80B5639069380A26511A3619"
    "00005E1854745D8573410481001AABF2AEB54CC504390C266E18B512"
    "0000A94B014173417341C9090000"
)


def message(norad=62686, payload=SHORT, crc=True):
    return {
        "norad_id": norad,
        "decoder": "lora",
        "protocol": "LORA",
        "message_type": "lora_frame",
        "decode_status": "decoded",
        "payload_hex": payload,
        "metadata": {"crc_valid": crc},
    }


class FossasatTelemetryTests(unittest.TestCase):

    def test_short_packet(self):
        result = parse(bytes.fromhex(SHORT))
        self.assertEqual(result["payload_identity"], "FO018")
        self.assertEqual(result["candidate_norad_id"], 62686)
        self.assertEqual(result["packet_type"], "0x04")
        self.assertEqual(result["application_bytes"], 16)

    def test_long_packet(self):
        result = parse(bytes.fromhex(LONG))
        self.assertEqual(result["payload_identity"], "FO021")
        self.assertEqual(result["packet_type"], "0x03")
        self.assertEqual(result["application_bytes"], 99)

    def test_invalid_length(self):
        self.assertIsNone(parse(bytes.fromhex(SHORT)[:-1]))

    def test_invalid_prefix(self):
        self.assertIsNone(parse(b"XX018" + bytes.fromhex(SHORT)[5:]))

    def test_invalid_packet_type(self):
        payload = bytearray.fromhex(SHORT)
        payload[5] = 0xFF
        self.assertIsNone(parse(bytes(payload)))

    def test_crc_required(self):
        result = enrich_message(message(crc=False))
        self.assertNotIn(
            "application_telemetry", result["metadata"]
        )

    def test_consistent_identity(self):
        result = enrich_message(message())
        telemetry = result["metadata"]["application_telemetry"]
        self.assertEqual(telemetry["identity_status"], "consistent")
        self.assertNotIn("verified", result["metadata"])

    def test_identity_mismatch(self):
        result = enrich_message(message(norad=66780))
        metadata = result["metadata"]
        telemetry = metadata["application_telemetry"]

        self.assertEqual(telemetry["identity_status"], "mismatch")
        self.assertFalse(metadata["verified"])
        self.assertTrue(metadata["crc_valid"])

    def test_original_identity_preserved(self):
        result = enrich_message(message(norad=66780))
        self.assertEqual(result["norad_id"], 66780)
        self.assertEqual(result["payload_hex"], SHORT)

    def test_unknown_identity(self):
        payload = b"FO999" + bytes.fromhex(SHORT)[5:]
        result = enrich_message(message(payload=payload.hex()))
        telemetry = result["metadata"]["application_telemetry"]
        self.assertEqual(telemetry["identity_status"], "unknown")

    def test_science_not_verified(self):
        result = parse(bytes.fromhex(SHORT))
        self.assertFalse(result["science_payload_verified"])
        self.assertEqual(
            result["interpretation_status"], "experimental"
        )

    def test_public_metadata(self):
        result = enrich_message(message())
        public = public_analysis(result["metadata"])
        telemetry = public["application_telemetry"]

        self.assertEqual(telemetry["payload_identity"], "FO018")
        self.assertEqual(telemetry["identity_status"], "consistent")
        self.assertFalse(telemetry["science_payload_verified"])


if __name__ == "__main__":
    unittest.main()
