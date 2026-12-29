import json
import subprocess
import tempfile
import unittest
import sys
import types

import numpy as np

from pathlib import Path
from unittest.mock import patch

from app.special_decoders import RadioMode
from app.lora_scan import ScanLimit
from app.gr_lora_recovery_worker import checked_payloads


class LoRaScanBudgetTests(unittest.TestCase):
    def test_long_recording_decodes_candidates_before_scan_budget_expires(self):
        from app.radio_modes import lora_frames

        phy = types.ModuleType("lora_phy")
        errors = types.ModuleType("lora_phy.errors")
        errors.LoRaPHYError = type("LoRaPHYError", (Exception,), {})

        class Receiver:
            def __init__(self, *_args):
                pass

            def demodulate(self, _signal):
                return ([object()],)

            def decode(self, _symbols):
                return [1, 2, 3, 4, 5], [4, 5]

        phy.LoRaReceiver = Receiver
        ticks = iter(range(100))
        with patch.dict(sys.modules, {"lora_phy": phy, "lora_phy.errors": errors}), \
             patch("app.radio_modes.time.monotonic", side_effect=lambda: next(ticks)), \
             patch("scipy.signal.resample_poly", side_effect=lambda x, *_: x), \
             patch("app.lora_scan.candidates", side_effect=lambda _x, sf: [(0, 20)] if sf == 7 else []):
            packets = list(lora_frames(np.zeros((100_000, 2), dtype=np.int8), 1000, 436_100_000))

        self.assertIn((b"\x01\x02\x03", 7), packets)


class LoRaRecoveryTests(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)

        self.iq = Path(temp.name) / "input.s8"
        self.iq.write_bytes(b"\x00\x00")

        self.context = {
            "protocol": "LORA",
            "frequency_hz": 400265000,
            "norad_id": 57794,
        }

        self.primary = {
            "message_type": "lora_frame",
            "payload_hex": "010203",
            "metadata": {"crc_valid": True},
        }

        self.recovered = {
            "message_type": "lora_frame",
            "payload_hex": "040506",
            "metadata": {"crc_valid": True},
        }

        for mock in (
            patch.dict("os.environ", {
                "GS_LORA_RECOVERY_PYTHON": "test-python"
            }),
            patch("app.frame_tools.enrich"),
            patch("app.ssdv.extend"),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def process(self):
        return RadioMode().process(
            self.iq, 250000, "start", self.context
        )

    def test_primary_success_skips_fallback(self):
        with patch("subprocess.run") as worker, \
             patch.object(RadioMode, "_recover_lora") as fallback:

            worker.return_value.stdout = json.dumps([self.primary])

            self.assertEqual(self.process(), [self.primary])
            fallback.assert_not_called()
            self.assertNotIn("_fallback_engine", self.context)

    def test_empty_primary_runs_fallback(self):
        with patch("subprocess.run") as worker, \
             patch.object(
                 RadioMode, "_recover_lora",
                 return_value=[self.recovered]
             ) as fallback:

            worker.return_value.stdout = "[]"

            self.assertEqual(self.process(), [self.recovered])
            fallback.assert_called_once()

            self.assertEqual(
                self.context["_fallback_engine"],
                "lora_recovery"
            )

    def test_primary_timeout_runs_fallback(self):
        with patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired("test", 55)
        ), patch.object(
            RadioMode, "_recover_lora",
            return_value=[self.recovered]
        ) as fallback:

            self.assertEqual(self.process(), [self.recovered])
            fallback.assert_called_once()

    def test_primary_budget_exhausted_runs_fallback(self):
        with patch(
            "subprocess.run",
            side_effect=subprocess.CalledProcessError(42, "test")
        ), patch.object(
            RadioMode, "_recover_lora",
            return_value=[self.recovered]
        ):

            self.assertEqual(self.process(), [self.recovered])

    def test_both_empty(self):
        with patch("subprocess.run") as worker, \
             patch.object(
                 RadioMode, "_recover_lora",
                 return_value=[]
             ):

            worker.return_value.stdout = "[]"

            self.assertEqual(self.process(), [])
            self.assertNotIn("_fallback_engine", self.context)

    def test_timeout_and_empty_fallback(self):
        with patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired("test", 55)
        ), patch.object(
            RadioMode, "_recover_lora",
            return_value=[]
        ):

            with self.assertRaises(ScanLimit) as cm:
                self.process()

            self.assertFalse(cm.exception.retryable)

    def test_primary_runtime_error_not_hidden(self):
        with patch(
            "subprocess.run",
            side_effect=subprocess.CalledProcessError(
                1, "test", stderr="Unexpected decoder failure"
            )
        ), patch.object(
            RadioMode, "_recover_lora"
        ) as fallback:

            with self.assertRaises(RuntimeError):
                self.process()

            fallback.assert_not_called()

    def test_recovery_burst_timestamp(self):
        packet = {
            "payload_hex": "010203",
            "crc_valid": True,
            "sf": 10,
            "burst_seconds": 15.25,
        }
        with patch("app.lora_recovery.recover", return_value=[packet]):
            messages = RadioMode()._recover_lora(
                self.iq, 250000,
                "2026-12-23T10:10:28+00:00",
                self.context,
            )
        self.assertEqual(len(messages), 1)
        self.assertEqual(
            messages[0]["captured_at"],
            "2026-12-23T10:10:43.250000+00:00",
        )
        self.assertTrue(messages[0]["metadata"]["timestamp_estimated"])

    def test_recovery_missing_burst_timestamp(self):
        packet = {
            "payload_hex": "010203",
            "crc_valid": True,
            "sf": 10,
        }
        with patch("app.lora_recovery.recover", return_value=[packet]):
            messages = RadioMode()._recover_lora(
                self.iq, 250000,
                "2026-12-23T10:10:28+00:00",
                self.context,
            )
        self.assertEqual(
            messages[0]["captured_at"],
            "2026-12-23T10:10:28+00:00",
        )
        self.assertFalse(messages[0]["metadata"]["timestamp_estimated"])

    def test_invalid_crc_rejected(self):
        for fields in (
            {"crc_valid": False, "crc": 1, "pay_len": 4},
            {"crc_valid": True, "crc": 0, "pay_len": 4},
            {"crc_valid": True, "crc": 1, "pay_len": 5},
            {"crc_valid": True, "crc": 1, "pay_len": True},
            None,
        ):
            self.assertEqual(
                list(checked_payloads(b"ABCD", [(0, fields)])),
                []
            )

    def test_valid_crc_accepted(self):
        fields = {
            "crc_valid": True,
            "crc": 1,
            "pay_len": 4,
        }

        self.assertEqual(
            list(checked_payloads(b"ABCD", [(0, fields)])),
            [b"ABCD"]
        )


if __name__ == "__main__":
    unittest.main()
