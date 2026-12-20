import unittest
from app.kowsar_telemetry import parse, enrich_message

FRAME = bytes.fromhex('54494E594753F20606601143011222524788066018570191090000880660185701910900008806601857026D2D090088066018570191090000880660185701910900008806601857026D2D09008806601857026D2D0900')


class MixedF2(unittest.TestCase):
    def test_4498(self):
        result = parse(FRAME)
        self.assertEqual((result['channel_count'],result['record_count']), (3,8))
        records = result['records']
        self.assertEqual([r['value_candidate'] for r in records],
                         [53794.0703125,2449,2449,601453,2449,2449,601453,601453])
        self.assertEqual([r['repeated'] for r in records], [False,False,True,False,True,True,True,True])
        self.assertEqual(records[3]['raw_hex'],'6D2D0900')

    def test_invalid_or_unverified(self):
        self.assertIsNone(parse(FRAME[:-1]))
        self.assertIsNone(parse(FRAME[:22]+b'\x03'+FRAME[23:]))
        self.assertIsNone(parse(FRAME[:21]+b'\x58'+FRAME[22:]))
        row=dict(norad_id=67264,protocol='LORA',decoder='lora',message_type='lora_frame',
                 payload_hex=FRAME.hex(), metadata={'crc_valid':False})
        self.assertNotIn('application_telemetry',enrich_message(row)['metadata'])
        row['metadata']['crc_valid']=True
        self.assertEqual(enrich_message(row)['metadata']['application_telemetry']['record_count'],8)
