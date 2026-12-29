import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.radio_modes import decode


class MorseFallbackFailureTests(unittest.TestCase):
    def test_deepcw_error_still_tries_secondary_decoder(self):
        with tempfile.TemporaryDirectory() as root:
            iq = Path(root) / "cw.iq"
            iq.write_bytes(b"\x00\x00" * (8000 * 3))

            with patch("app.radio_modes.importlib.util.find_spec", return_value=object()), \
                 patch("app.cw_deepcw.recover_deepcw", side_effect=RuntimeError("model error")), \
                 patch("app.cw_bursts.recover_bursts", return_value=None), \
                 patch("app.cw_continuous.recover_continuous", return_value=None), \
                 patch("app.cw_recovery.recover", return_value=None), \
                 patch("app.radio_modes.cw_text", return_value="ABCDEF"):
                messages = decode("CW", iq, 8000, "2026-12-28T10:00:00Z", 437_000_000, norad_id=12345)

        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["message_content"], "ABCDEF")
        self.assertEqual(messages[0]["metadata"]["decoder_approach"], "cw_envelope_fallback")
