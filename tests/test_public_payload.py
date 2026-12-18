import json
import unittest
from app.public_payload import approved_payload

class TestPublicPayload(unittest.TestCase):
    def test_policy(self):
        row = dict(norad_id=67264, decoder='lora', protocol='LORA',
                   payload_hex='54494e594753ff', metadata=json.dumps(dict(crc_valid=True, sf=8, bandwidth_hz=125000, length=7)))
        self.assertEqual(approved_payload(row), '54494E594753FF')
        for change in (dict(norad_id=1), dict(payload_hex='ABCD'), dict(metadata='{}'), dict(decoder='other')):
            self.assertIsNone(approved_payload({**row, **change}))
