import unittest
from app.content import readable, interpret, voice_candidate


class Content(unittest.TestCase):
    def test_text(self):
        self.assertEqual(readable("Güneş".encode()),"Güneş")
        for raw in [b"\xff",b"\x01", "ab\u202ecd".encode()]:
            self.assertIsNone(readable(raw))

    def test_privacy(self):
        for text,kind in [(":CALL     :hello","aprs_direct"),("hello","store_forward")]:
            msg=dict(decode_status="decoded",metadata={"protocol_analysis":dict(
                decoded_text=text,structure_valid=True,destination="BBS")})
            interpret(msg)
            item=msg["metadata"]["content_text"]
            self.assertEqual(item["kind"],kind)
            self.assertFalse(item["public"])

    def test_silence_and_noise(self):
        import numpy as np
        self.assertFalse(voice_candidate(np.zeros(8000)))
        self.assertFalse(voice_candidate(np.random.default_rng(42).normal(size=32000)))
