import unittest
from app.frame_tools import hex_frames, measurements


class FrameTools(unittest.TestCase):
    def test_hex(self):
        data = bytes(range(20))
        lines = '  000:  '+data[:16].hex(' ')+'  xxx\n  010:  '+data[16:].hex(' ')+'  xxx'
        self.assertEqual(list(hex_frames(lines)), [data])

    def test_allowlist(self):
        fields = dict(measurements({"eps":{"voltage":3.2, "temp":float('nan')}, "address":123}))
        self.assertEqual(fields, {"eps.voltage":3.2})
