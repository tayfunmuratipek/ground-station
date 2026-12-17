import unittest
from unittest.mock import patch
from pathlib import Path
import tempfile
from app.special_decoders import Meteor, register_special
from app.decoder_context import build_decoder_contexts
from app.decoder_registry import DecoderRegistry


class Special(unittest.TestCase):
    def test_lrpt(self):
        tx = dict(norad_id=59051, satellite_name="Meteor", frequency_type="exact",
                  low_hz=137100000, high_hz=137100000)
        self.assertEqual(build_decoder_contexts({"transmitters":[tx]})[0]["protocol"], "LRPT")
        r = DecoderRegistry()
        register_special(r)
        self.assertFalse(r.find_compatible(norad_id=123, protocols=["LRPT"], available_only=False))

    def test_blank(self):
        with tempfile.TemporaryDirectory() as root, patch("subprocess.run") as run:
            self.assertEqual(Meteor().process(Path(root)/"test",240000,"now",{}), [])
            self.assertEqual(run.call_count, 2)
