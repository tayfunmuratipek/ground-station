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

    def test_orbcomm(self):
        value = '1F2866494E4B5FB55F49B9A9DA506C4428906B0691095066'
        row = dict(decoder='orbcomm', protocol='ORBCOMM', payload_hex=value,
                   metadata=json.dumps({'orbcomm_ephemeris': dict(satellite_id='0x28', latitude_deg=11.8096,
                       longitude_deg=-18.01197, altitude_km=693.852, speed_km_s=7.17)}))
        self.assertEqual(approved_payload(row), value)
        self.assertIsNone(approved_payload({**row, 'payload_hex': value[:-2] + '00'}))
        self.assertIsNone(approved_payload({**row, 'metadata': '{}'}))
