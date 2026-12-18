import json
import unittest
from app.public_payload import approved_payload

class TestPublicPayload(unittest.TestCase):
    def test_policy(self):
        row = dict(norad_id=67264, decoder='lora', protocol='LORA',
                   payload_hex='54494e594753ff', metadata=json.dumps(dict(crc_valid=True, sf=8, bandwidth_hz=125000, length=7)))
        self.assertEqual(approved_payload(row), '54494E594753FF')
        self.assertEqual(approved_payload({**row, 'norad_id': 1}), '54494E594753FF')
        for change in (dict(payload_hex='ABCD'), dict(metadata='{}'), dict(decoder='other')):
            self.assertIsNone(approved_payload({**row, **change}))

    def test_orbcomm(self):
        value = '1F2866494E4B5FB55F49B9A9DA506C4428906B0691095066'
        row = dict(decoder='orbcomm', protocol='ORBCOMM', payload_hex=value,
                   metadata=json.dumps({'orbcomm_ephemeris': dict(satellite_id='0x28', latitude_deg=11.8096,
                       longitude_deg=-18.01197, altitude_km=693.852, speed_km_s=7.17)}))
        self.assertEqual(approved_payload(row), value)
        self.assertIsNone(approved_payload({**row, 'payload_hex': value[:-2] + '00'}))
        self.assertIsNone(approved_payload({**row, 'metadata': '{}'}))

    def test_numeric_aprs(self):
        def address(call, last):
            return bytes(c << 1 for c in call.ljust(6).encode()) + bytes([0x60 | last])
        frame = address('APRS', 0) + address('SAT', 1) + b'\x03\xf0T#001,001,002,003,004,005,10101010'
        row = dict(decoder='gr-satellites', protocol='AX25', payload_hex=frame.hex(),
                   metadata=json.dumps({'aprs_telemetry': dict(sequence=1, channels=[1,2,3,4,5], digital='10101010')}))
        self.assertEqual(approved_payload(row), frame.hex().upper())
        self.assertIsNone(approved_payload({**row, 'payload_hex': (frame+b' private text').hex()}))
        self.assertIsNone(approved_payload({**row, 'payload_hex': '801C'}))
