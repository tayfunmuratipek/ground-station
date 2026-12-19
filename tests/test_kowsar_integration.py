import copy
import unittest

from app.kowsar_telemetry import enrich_message
from app.public_metadata import public_analysis


PAYLOAD = (
    "54494E594753F2"
    "060660154301B7B1BCBE"
    "060660154302EDAA8CBC"
    "060660154303BF3A053E"
    "06066030430100000000"
    "06066030430200000000"
    "06066031430102000000"
    "06066011430130538346"
    "06066011430130538346"
)


class KowsarIntegrationTests(unittest.TestCase):

    def setUp(self):
        self.message = {
            "norad_id": 67264,
            "protocol": "LORA",
            "decoder": "lora",
            "message_type": "lora_frame",
            "decode_status": "decoded",
            "payload_hex": PAYLOAD,
            "metadata": {
                "crc_valid": True,
                "sf": 8,
                "bandwidth_hz": 125000,
                "length": 87,
            },
        }

    def test_verified_message(self):
        result = enrich_message(self.message)
        telemetry = result["metadata"]["application_telemetry"]
        self.assertEqual(telemetry["record_count"], 8)
        self.assertEqual(telemetry["channel_count"], 7)

    def test_other_satellite(self):
        self.message["norad_id"] = 12345
        before = copy.deepcopy(self.message)
        self.assertEqual(enrich_message(self.message), before)

    def test_unverified_crc(self):
        self.message["metadata"]["crc_valid"] = False
        before = copy.deepcopy(self.message)
        self.assertEqual(enrich_message(self.message), before)

    def test_missing_crc(self):
        del self.message["metadata"]["crc_valid"]
        before = copy.deepcopy(self.message)
        self.assertEqual(enrich_message(self.message), before)

    def test_invalid_hex(self):
        self.message["payload_hex"] = "INVALID"
        before = copy.deepcopy(self.message)
        self.assertEqual(enrich_message(self.message), before)

    def test_original_fields_preserved(self):
        before = copy.deepcopy(self.message)
        result = enrich_message(self.message)

        for key in before:
            if key != "metadata":
                self.assertEqual(result[key], before[key])

        for key, value in before["metadata"].items():
            self.assertEqual(result["metadata"][key], value)

    def test_public_metadata(self):
        result = enrich_message(self.message)
        public = public_analysis(result["metadata"])
        telemetry = public["application_telemetry"]

        self.assertEqual(telemetry["record_count"], 8)
        self.assertEqual(telemetry["channel_count"], 7)
        self.assertEqual(len(telemetry["records"]), 8)
        self.assertTrue(telemetry["records"][-1]["repeated"])

    def test_idempotent(self):
        first = copy.deepcopy(enrich_message(self.message))
        second = enrich_message(self.message)
        self.assertEqual(first, second)

    def test_other_protocol(self):
        self.message["protocol"] = "AX25"
        before = copy.deepcopy(self.message)
        self.assertEqual(enrich_message(self.message), before)

    def test_failed_message(self):
        self.message["decode_status"] = "failed"
        before = copy.deepcopy(self.message)
        self.assertEqual(enrich_message(self.message), before)


if __name__ == "__main__":
    unittest.main()
