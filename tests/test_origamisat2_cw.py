import unittest

from app.origamisat2_cw import (
    decode_payload,
    extract_packets,
)


PAYLOAD = (
    "81 7E 79 2B 84 1A 05 7A 82 75 "
    "90 00 00 00 00 83 84 8E 00 "
    "6A CC F2 5B 4B 42 48 3E 00"
)

HEADER = "JS1YRU ORIGAMI2"
FRAME = f"{HEADER} {PAYLOAD}"


class OrigamiSat2CWTests(unittest.TestCase):

    def test_battery_voltage(self):
        self.assertEqual(
            decode_payload(PAYLOAD)["battery_voltage_v"],
            7.875,
        )

    def test_current_big_endian(self):
        result = decode_payload(PAYLOAD)

        self.assertEqual(
            result["battery_current_raw"], 0x792B
        )

        self.assertAlmostEqual(
            result["battery_current_formula_result"],
            (0x792B - 32767) / 10.9225,
            places=5,
        )

        self.assertFalse(
            result["battery_current_unit_confirmed"]
        )

    def test_temperatures(self):
        result = decode_payload(PAYLOAD)

        self.assertEqual(result["battery_temperature_c"], 4)
        self.assertEqual(result["bus_temperature_c"], 3)
        self.assertEqual(result["c_band_temperature_c"], 4)

    def test_operating_mode(self):
        mode = decode_payload(PAYLOAD)["satellite_mode"]

        self.assertTrue(mode["uvc_enabled"])
        self.assertEqual(mode["operating_mode"], "normal")
        self.assertEqual(mode["uvc_level"], "startup_successful")
        self.assertFalse(mode["transition_in_progress"])

    def test_solar_generation(self):
        solar = decode_payload(PAYLOAD)["solar_generation"]

        self.assertTrue(solar["sap_y_plus_minus"])
        self.assertTrue(solar["sap_x_minus"])
        self.assertTrue(solar["sap_z_plus"])
        self.assertFalse(solar["sap_z_minus"])
        self.assertFalse(solar["thin_film_solar_cell"])

    def test_switches(self):
        switches = decode_payload(PAYLOAD)["switch_status"]

        self.assertTrue(switches["imu"])
        self.assertTrue(switches["tfsc_iv"])
        self.assertFalse(switches["camera"])
        self.assertFalse(switches["adcs"])

    def test_angular_velocities(self):
        self.assertEqual(
            decode_payload(PAYLOAD)["angular_velocity_deg_s"],
            {"x": -0.5, "y": 0.3, "z": -1.0},
        )

    def test_command_ids(self):
        result = decode_payload(PAYLOAD)

        self.assertEqual(
            result["last_command_ids"],
            {"obc": 0x90, "adcs": 0, "raspi": 0},
        )

        self.assertEqual(result["obc_command_result_raw"], 0)
        self.assertEqual(result["adcs_mode"], "START UP")

    def test_counters(self):
        result = decode_payload(PAYLOAD)

        self.assertEqual(result["obc_startup_count"], 142)
        self.assertEqual(result["reservation_command_count"], 0)
        self.assertEqual(
            result["bus_communication_fuse_cut_count"], 0
        )

    def test_satellite_time(self):
        self.assertEqual(
            decode_payload(PAYLOAD)["satellite_unix_time"],
            0x6ACCF25B,
        )

    def test_uvc_thresholds(self):
        self.assertEqual(
            decode_payload(PAYLOAD)["uvc_thresholds_v"],
            {
                "normal_mode": 7.5,
                "safe_mode": 6.6,
                "level_1": 7.2,
                "level_2": 6.2,
            },
        )

    def test_complete_frame(self):
        self.assertEqual(len(extract_packets(FRAME)), 1)

    def test_compact_payload(self):
        text = HEADER + " " + PAYLOAD.replace(" ", "")
        self.assertEqual(len(extract_packets(text)), 1)

    def test_repeated_frames_preserved(self):
        packets = extract_packets(" ".join([FRAME] * 5))

        self.assertEqual(len(packets), 5)

        self.assertEqual(
            [p["transmission_index"] for p in packets],
            [1, 2, 3, 4, 5],
        )

    def test_incomplete_frames_not_combined(self):
        parts = PAYLOAD.split()

        text = (
            HEADER + " " + " ".join(parts[:14])
            + " " + HEADER + " " + " ".join(parts[14:])
        )

        self.assertEqual(extract_packets(text), [])

    def test_unknown_character_rejected(self):
        self.assertEqual(
            extract_packets(FRAME.replace("79", "7?", 1)),
            [],
        )

    def test_missing_byte_rejected(self):
        self.assertEqual(extract_packets(FRAME[:-3]), [])

    def test_extra_byte_rejected(self):
        self.assertEqual(extract_packets(FRAME + " FF"), [])

    def test_missing_header_rejected(self):
        self.assertEqual(extract_packets(PAYLOAD), [])

    def test_wrong_callsign_rejected(self):
        self.assertEqual(
            extract_packets(FRAME.replace("JS1YRU", "JS1YRX")),
            [],
        )

    def test_partial_prefix_ignored(self):
        packets = extract_packets("42 48 3E 00 " + FRAME)
        self.assertEqual(len(packets), 1)

    def test_invalid_frame_does_not_discard_valid_frame(self):
        packets = extract_packets(
            HEADER + " 81 80 7? " + FRAME
        )

        self.assertEqual(len(packets), 1)
        self.assertEqual(packets[0]["transmission_index"], 2)

    def test_no_false_verification(self):
        result = extract_packets(FRAME)[0]

        self.assertTrue(result["structure_valid"])
        self.assertFalse(result["verified"])
        self.assertFalse(result["checksum_available"])


if __name__ == "__main__":
    unittest.main()
