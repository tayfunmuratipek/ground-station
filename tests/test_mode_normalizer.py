import unittest

from app.mode_normalizer import (
    normalize_label,
    normalize_modes,
    classify_mode,
)


class TestModeNormalizer(unittest.TestCase):

    def test_detects_common_modulations(self):
        cases = {
            "FM": "FM",
            "NFM": "NFM",
            "AFSK": "AFSK",
            "GFSK": "GFSK",
            "GMSK": "GMSK",
            "FSK": "FSK",
            "BPSK": "BPSK",
            "QPSK": "QPSK",
            "OQPSK": "OQPSK",
            "DQPSK": "DQPSK",
            "DBPSK": "DBPSK",
            "8-QAM": "QAM",
            "OFDM": "OFDM",
            "LORA": "LORA",
            "CW": "CW",
            "USB": "USB",
            "LSB": "LSB",
        }

        for label, expected in cases.items():
            with self.subTest(label=label):
                result = normalize_label(label)
                self.assertIn(expected, result["modulations"])

    def test_detects_protocols(self):
        cases = {
            "AX.100": "AX100",
            "AX.25": "AX25",
            "APRS": "AX25",
            "FT8": "FT8",
            "WSJT": "WSJT",
            "SIDLOC": "SIDLOC",
            "D-STAR": "DSTAR",
            "MOBITEX": "MOBITEX",
            "PACKET": "PACKET",
        }

        for label, expected in cases.items():
            with self.subTest(label=label):
                result = normalize_label(label)
                self.assertIn(expected, result["protocols"])

    def test_detects_data_formats(self):
        cases = {
            "SSTV": "SSTV",
            "SSDV": "SSDV",
            "APT": "APT",
            "LRPT": "LRPT",
            "HRPT": "HRPT",
            "AHRPT": "AHRPT",
            "DVB-S2": "DVB_S2",
            "RTTY": "RTTY",
            "DATV": "DATV",
        }

        for label, expected in cases.items():
            with self.subTest(label=label):
                result = normalize_label(label)
                self.assertIn(expected, result["data_formats"])

    def test_detects_voice_service(self):
        result = normalize_label("FM VOICE")

        self.assertIn("FM", result["modulations"])
        self.assertIn("VOICE", result["service_types"])
        self.assertTrue(result["has_signal_type"])

    def test_detects_ao7_transponder_modes(self):
        self.assertIn(
            "A",
            normalize_label("A")["transponder_modes"],
        )
        self.assertIn(
            "B C",
            normalize_label("B C")["transponder_modes"],
        )

    def test_detects_duv_as_fsk_at_200_baud(self):
        result = normalize_label("DUV")

        self.assertIn("FSK", result["modulations"])
        self.assertIn(200, result["symbol_rates_baud"])

    def test_detects_catalogue_rate_shorthand(self):
        cases = {
            "1k2": 1200,
            "2k4": 2400,
            "4k8": 4800,
            "9k6": 9600,
        }

        for label, expected in cases.items():
            with self.subTest(label=label):
                result = normalize_label(label)
                self.assertIn(expected, result["symbol_rates_baud"])

    def test_detects_explicit_kilobaud_and_megabaud_rates(self):
        cases = {
            "1.2K": 1200,
            "9.6K": 9600,
            "1M": 1000000,
        }

        for label, expected in cases.items():
            with self.subTest(label=label):
                result = normalize_label(label)
                self.assertIn(expected, result["symbol_rates_baud"])

    def test_detects_explicit_baud_notation(self):
        result = normalize_label("9600 baud")

        self.assertIn(9600, result["symbol_rates_baud"])

    def test_deduplicates_and_sorts_symbol_rates(self):
        result = normalize_label("1k2 1200 baud 9k6")

        self.assertEqual(
            result["symbol_rates_baud"],
            [1200, 9600],
        )

    def test_preserves_original_label(self):
        result = normalize_label("  GMSK  ")

        self.assertEqual(result["raw_label"], "GMSK")
        self.assertEqual(result["normalized_label"], "GMSK")

    def test_handles_missing_label(self):
        for label in ("", "   ", None):
            with self.subTest(label=label):
                result = normalize_label(label)

                self.assertTrue(result["missing_label"])
                self.assertFalse(result["has_signal_type"])

    def test_handles_non_string_label(self):
        result = normalize_label(9600)

        self.assertEqual(result["raw_label"], "9600")
        self.assertTrue(result["unknown"])

    def test_identifies_rate_only_label(self):
        result = normalize_label("9k6")

        self.assertTrue(result["has_rate_only"])
        self.assertFalse(result["has_signal_type"])
        self.assertIn(9600, result["symbol_rates_baud"])

    def test_identifies_unknown_label(self):
        result = normalize_label("UNKNOWN-MODE-X")

        self.assertTrue(result["unknown"])
        self.assertFalse(result["has_signal_type"])

    def test_normalizes_multiple_modes(self):
        result = normalize_modes([
            "GMSK",
            "AX.25",
            "9600 baud",
            "GMSK",
            "SSTV",
        ])

        self.assertIn("GMSK", result["modulations"])
        self.assertIn("AX25", result["protocols"])
        self.assertIn("SSTV", result["data_formats"])
        self.assertIn(9600, result["symbol_rates_baud"])

        self.assertEqual(result["rate_only_count"], 1)
        self.assertEqual(result["fully_unknown_labels"], [])

    def test_separates_rate_only_and_fully_unknown_labels(self):
        result = normalize_modes([
            "4k8",
            "UNRECOGNIZED-MODE",
            "GMSK",
        ])

        self.assertEqual(result["rate_only_labels"], ["4k8"])
        self.assertEqual(
            result["fully_unknown_labels"],
            ["UNRECOGNIZED-MODE"],
        )
        self.assertEqual(
            result["unknown_labels"],
            ["4k8", "UNRECOGNIZED-MODE"],
        )

    def test_identifies_recognized_labels_in_mixed_modes(self):
        result = normalize_modes([
            "GMSK",
            "AX.25",
            "SSTV",
            "9k6",
            "UNRECOGNIZED-MODE",
        ])

        self.assertEqual(
            result["recognized_labels"],
            ["GMSK", "AX.25", "SSTV"],
        )

    def test_handles_empty_mode_list(self):
        result = normalize_modes([])

        self.assertEqual(result["modulations"], [])
        self.assertEqual(result["protocols"], [])
        self.assertEqual(result["symbol_rates_baud"], [])
        self.assertEqual(result["missing_label_count"], 0)

    def test_classify_mode_returns_all_detected_categories(self):
        result = classify_mode("GMSK AX.25 SSTV")

        self.assertIn("GMSK", result)
        self.assertIn("AX25", result)
        self.assertIn("SSTV", result)


if __name__ == "__main__":
    unittest.main()
