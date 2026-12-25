import unittest

from app.arica2_cw import (
    decode,
    decode_cw1,
    decode_cw2,
    angular_velocity,
)


def payload(length, fields):
    bits = ["0"] * length

    for start, end, value in fields:
        encoded = f"{value:0{end - start}b}"

        assert len(encoded) == end - start

        bits[start:end] = encoded

    return f"{int(''.join(bits), 2):0{length // 4}X}"


class Arica2ExtendedTests(unittest.TestCase):

    def test_cw1_zero(self):
        result = decode_cw1("0" * 16)

        self.assertEqual(result["packet_type"], "CW1")
        self.assertFalse(result["verified"])
        self.assertFalse(result["antenna_deployed"])
        self.assertEqual(
            result["spresense_1_mode"],
            "setup_before_cw",
        )

    def test_cw1_flags(self):
        result = decode_cw1(payload(64, [
            (0, 4, 9),
            (4, 5, 1),
            (5, 6, 1),
            (6, 11, 31),
            (11, 15, 15),
            (23, 24, 1),
            (24, 25, 1),
        ]))

        self.assertEqual(result["last_uhf_command_id"], 9)
        self.assertTrue(result["setup_completed"])
        self.assertTrue(result["antenna_deployed"])
        self.assertTrue(result["motor_driver_powered"])
        self.assertTrue(result["imu_powered"])
        self.assertTrue(
            all(result["spresense_1_subcores"].values())
        )
        self.assertTrue(
            all(result["spresense_2_subcores"].values())
        )

    def test_cw1_modes(self):
        result = decode_cw1(payload(64, [
            (58, 61, 4),
            (61, 64, 6),
        ]))

        self.assertEqual(
            result["spresense_1_mode"], "grb_detection"
        )
        self.assertEqual(
            result["spresense_2_mode"], "camera"
        )

    def test_cw1_angular_velocity(self):
        result = decode_cw1(payload(64, [
            (36, 41, 3),
            (41, 46, 16),
            (46, 51, 15),
        ]))

        values = result["angular_velocity"]

        self.assertEqual(values["x"]["lower_deg_s"], 0.615)
        self.assertEqual(values["x"]["upper_deg_s"], 0.895)

        self.assertEqual(values["y"]["lower_deg_s"], -0.377)
        self.assertEqual(values["y"]["upper_deg_s"], -0.173)

        self.assertEqual(
            values["z"]["interpretation"],
            "ambiguous_documentation",
        )

    def test_ambiguous_angular_codes(self):
        for raw in (15, 23, 24):
            result = angular_velocity(raw)

            self.assertIsNone(result["lower_deg_s"])
            self.assertIsNone(result["upper_deg_s"])

    def test_undocumented_angular_code(self):
        self.assertEqual(
            angular_velocity(31)["interpretation"],
            "undocumented",
        )

    def test_negative_saturation(self):
        result = angular_velocity(30)

        self.assertIsNone(result["lower_deg_s"])
        self.assertEqual(result["upper_deg_s"], -10.0)

    def test_cw2_gps_time(self):
        result = decode_cw2(payload(48, [
            (7, 12, 23),
            (12, 18, 59),
            (18, 24, 58),
        ]))

        self.assertEqual(result["gps_time"], {
            "hour": 23,
            "minute": 59,
            "second": 58,
            "range_valid": True,
        })

    def test_cw2_invalid_gps_time(self):
        result = decode_cw2(payload(48, [
            (7, 12, 31),
            (12, 18, 63),
            (18, 24, 63),
        ]))

        self.assertFalse(
            result["gps_time"]["range_valid"]
        )

    def test_cw2_coordinates(self):
        result = decode_cw2(payload(48, [
            (24, 25, 1),
            (25, 32, 28),
            (32, 33, 0),
            (33, 41, 15),
            (41, 48, 80),
        ]))

        self.assertEqual(
            result["gps_latitude_hemisphere"], "N"
        )
        self.assertEqual(
            result["gps_longitude_hemisphere"], "W"
        )
        self.assertEqual(result["gps_latitude_raw"], 28)
        self.assertEqual(result["gps_longitude_raw"], 15)
        self.assertEqual(result["gps_altitude_raw"], 80)
        self.assertFalse(
            result["gps_coordinates_scale_confirmed"]
        )

    def test_cw2_camera_flags(self):
        result = decode_cw2(payload(48, [
            (4, 5, 1),
            (5, 6, 1),
            (6, 7, 1),
        ]))

        self.assertTrue(result["thumbnail_ready"])
        self.assertTrue(result["jpeg_ready"])
        self.assertTrue(
            result["gps_not_updated_for_six_hours"]
        )

    def test_explicit_alignment_required(self):
        for packet_type, length in (
            ("CW1", 16),
            ("CW2", 12),
            ("CW3", 14),
        ):
            text = "0" * length

            self.assertIsNone(decode(text))

            self.assertIsNone(decode(
                text,
                packet_type=packet_type,
            ))

            result = decode(
                text,
                packet_type=packet_type,
                alignment_confirmed=True,
            )

            self.assertIsNotNone(result)
            self.assertFalse(result["verified"])

    def test_wrong_length_rejected(self):
        for packet_type, length in (
            ("CW1", 16),
            ("CW2", 12),
            ("CW3", 14),
        ):
            for invalid in (
                "0" * (length - 1),
                "0" * (length + 1),
                "0" * (length - 1) + "?",
            ):
                self.assertIsNone(decode(
                    invalid,
                    packet_type=packet_type,
                    alignment_confirmed=True,
                ))


if __name__ == "__main__":
    unittest.main()
