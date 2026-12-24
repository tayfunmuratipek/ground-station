import unittest

from app.arica2_cw import decode, decode_cw3


class Arica2CWTests(unittest.TestCase):

    def test_partial_real_reception_rejected(self):
        self.assertIsNone(
            decode(
                "AC5650DF",
                packet_type="CW3",
                alignment_confirmed=True,
            )
        )

    def test_unknown_packet_rejected(self):
        self.assertIsNone(
            decode("00000000000000")
        )

    def test_unconfirmed_alignment_rejected(self):
        self.assertIsNone(
            decode("00000000000000", packet_type="CW3")
        )

    def test_invalid_hex_rejected(self):
        with self.assertRaises(ValueError):
            decode_cw3("0000000000000?")

    def test_battery_voltage_conversion(self):
        result = decode_cw3("00000000000064")
        self.assertAlmostEqual(
            result["battery_voltage_v"],
            6.9978,
            places=6,
        )

    def test_zero_payload(self):
        result = decode_cw3("00000000000000")

        self.assertEqual(result["battery_voltage_v"], 6.1)
        self.assertTrue(result["battery_heater_on"])
        self.assertEqual(result["power_flow"], "charge")
        self.assertFalse(any(result["pdm_status"].values()))
        self.assertFalse(result["verified"])

    def test_gamma_ray_detector_status(self):
        bits = ["0"] * 56
        bits[16] = "1"

        payload = f"{int(''.join(bits), 2):014X}"

        result = decode_cw3(payload)

        self.assertTrue(
            result["pdm_status"]["gamma_ray_detector"]
        )

    def test_all_power_channels_on(self):
        result = decode_cw3("FFFFFFFFFFFFFF")

        self.assertTrue(all(result["pdm_status"].values()))
        self.assertFalse(result["battery_heater_on"])
        self.assertEqual(result["power_flow"], "discharge")
        self.assertFalse(result["verified"])


if __name__ == "__main__":
    unittest.main()
