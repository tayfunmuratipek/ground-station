import unittest
from unittest.mock import patch

from app.frame_tools import enrich
from app.science_priority import (
    science_priority,
    decode_job_priority,
    protected_science_norad_ids,
    load_catalog,
)
from tests.test_cas9_telemetry import frame


class Cas9IntegrationTests(unittest.TestCase):

    def task(self, norad=50466, frequency=435725000,
             modes=None):
        return {
            "norad_id": norad,
            "center_frequency_hz": frequency,
            "modes": modes or ["FSK"],
        }

    def message(self):
        return {
            "payload_hex": frame().hex(),
            "decode_status": "decoded",
            "metadata": {},
        }

    def test_science_priority(self):
        self.assertEqual(science_priority(self.task()), 60)

    def test_gmsk_priority(self):
        self.assertEqual(
            science_priority(self.task(modes=["GMSK"])), 60
        )

    def test_wrong_frequency(self):
        self.assertEqual(
            science_priority(
                self.task(frequency=435575000)
            ), 30
        )

    def test_wrong_satellite(self):
        self.assertEqual(
            science_priority(self.task(norad=12345)), 30
        )

    def test_cw_not_science(self):
        self.assertEqual(
            science_priority(self.task(modes=["CW"])), 1
        )

    def test_iq_protection(self):
        self.assertIn(50466, protected_science_norad_ids())

    def test_catalog_parser(self):
        entry = load_catalog()["50466"]
        self.assertEqual(entry["kaitai_parser"], "cas9")
        self.assertFalse(entry["science_payload_verified"])

    def test_decode_job_priority(self):
        self.assertEqual(
            decode_job_priority({
                "norad_id": 50466,
                "decoder_name": "gr-satellites",
                "decode_context": {
                    "frequency_hz": 435725000,
                    "modulation": "FSK",
                    "protocol": "AX25",
                }
            }), 60
        )

    @patch("app.frame_tools.subprocess.run")
    def test_pipeline_integration(self, run):
        run.return_value.stdout = "[{}]"
        run.return_value.stderr = ""

        msg = self.message()
        enrich([msg], "ax25", 50466)

        result = msg["metadata"]["application_telemetry"]

        self.assertEqual(result["decoder"], "cas9_thermal")
        self.assertEqual(len(result["numeric_fields"]), 4)
        self.assertFalse(result["science_payload_verified"])

    @patch("app.frame_tools.subprocess.run")
    def test_failed_integrity_rejected(self, run):
        run.return_value.stdout = "[{}]"
        run.return_value.stderr = ""

        for key in ("verified", "crc_valid", "crc_ok"):
            for value in (False, 0):
                msg = self.message()
                msg["metadata"][key] = value

                enrich([msg], "ax25", 50466)

                self.assertNotIn(
                    "application_telemetry", msg["metadata"]
                )

    @patch("app.frame_tools.subprocess.run")
    def test_partial_frame_rejected(self, run):
        run.return_value.stdout = "[{}]"
        run.return_value.stderr = ""

        msg = self.message()
        msg["decode_status"] = "partial"

        enrich([msg], "ax25", 50466)

        self.assertNotIn(
            "application_telemetry", msg["metadata"]
        )

    @patch("app.frame_tools.subprocess.run")
    def test_unrelated_satellite(self, run):
        run.return_value.stdout = "[{}]"
        run.return_value.stderr = ""

        msg = self.message()

        enrich([msg], "ax25", 12345)

        self.assertNotIn(
            "application_telemetry", msg["metadata"]
        )


if __name__ == "__main__":
    unittest.main()
