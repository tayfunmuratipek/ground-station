import unittest

from app.cas9_telemetry import parse


def frame():
    def address(name, last):
        return bytes(
            ord(c) << 1 for c in name.ljust(6)
        ) + bytes([0x61 if last else 0x60])

    data = bytearray(
        address("CQ", False)
        + address("CAS9", True)
        + bytes([0x03, 0xF0, 0x01])
        + bytes(125)
    )

    data[17:23] = bytes.fromhex("00010001007e")
    data[72:76] = bytes([3, 5, 2, 7])
    data[79] = 24
    data[80] = 244

    return data


class Cas9TelemetryTests(unittest.TestCase):

    def test_valid_packet(self):
        result = parse(frame())
        self.assertIsNotNone(result)
        fields = result["numeric_fields"]
        self.assertEqual(len(fields), 4)
        self.assertEqual(fields[0]["value"], 3.5)
        self.assertEqual(fields[1]["value"], 2.7)
        self.assertEqual(fields[2]["value"], 24)
        self.assertEqual(fields[3]["value"], -12)

    def test_experimental_only(self):
        result = parse(frame())
        self.assertFalse(result["science_payload_verified"])
        self.assertEqual(
            result["interpretation_status"], "experimental"
        )
        self.assertTrue(all(
            field["unit"] is None
            for field in result["numeric_fields"]
        ))

    def test_raw_values_preserved(self):
        fields = parse(frame())["numeric_fields"]
        self.assertEqual(fields[0]["raw_hex"], "0305")
        self.assertEqual(fields[3]["raw_hex"], "f4")

    def test_truncated_packet(self):
        self.assertIsNone(parse(frame()[:-1]))

    def test_oversized_packet(self):
        self.assertIsNone(parse(frame() + b"\x00"))

    def test_invalid_source(self):
        data = frame()
        data[7] = ord("X") << 1
        self.assertIsNone(parse(data))

    def test_invalid_destination(self):
        data = frame()
        data[0] = ord("X") << 1
        self.assertIsNone(parse(data))

    def test_invalid_address_encoding(self):
        data = frame()
        data[0] |= 1
        self.assertIsNone(parse(data))

    def test_invalid_address_extension(self):
        data = frame()
        data[6] |= 1
        self.assertIsNone(parse(data))

    def test_invalid_control(self):
        data = frame()
        data[14] = 0xFF
        self.assertIsNone(parse(data))

    def test_invalid_pid(self):
        data = frame()
        data[15] = 0
        self.assertIsNone(parse(data))

    def test_photo_packet_not_telemetry(self):
        data = frame()
        data[16] = 3
        self.assertIsNone(parse(data))

    def test_invalid_function_code(self):
        data = frame()
        data[22] = 0
        self.assertIsNone(parse(data))

    def test_invalid_decimal(self):
        for offset in (73, 75):
            data = frame()
            data[offset] = 10
            self.assertIsNone(parse(data))

    def test_invalid_input(self):
        self.assertIsNone(parse(None))
        self.assertIsNone(parse("invalid"))

    def test_signed_temperature_limits(self):
        data = frame()
        data[79] = 128
        data[80] = 127
        fields = parse(data)["numeric_fields"]
        self.assertEqual(fields[2]["value"], -128)
        self.assertEqual(fields[3]["value"], 127)
