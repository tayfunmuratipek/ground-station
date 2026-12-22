import unittest

from app.kiss_transport import InnerKISSParser, reconstruct


class InnerKISSTests(unittest.TestCase):

    def test_no_control_byte(self):
        p = InnerKISSParser()
        frames = p.feed(bytes.fromhex("C0010203C0"))
        self.assertEqual(frames[0]["payload"], b"\x01\x02\x03")

    def test_first_payload_byte_preserved(self):
        p = InnerKISSParser()
        frames = p.feed(bytes.fromhex("C0091234C0"))
        self.assertEqual(frames[0]["payload"], b"\x09\x12\x34")

    def test_split_packet(self):
        p = InnerKISSParser()
        self.assertEqual(p.feed(bytes.fromhex("C00102"), 0), [])
        frames = p.feed(bytes.fromhex("03C0"), 1)
        self.assertEqual(frames[0]["payload"], b"\x01\x02\x03")
        self.assertEqual(frames[0]["sources"], [0, 1])

    def test_escape_split(self):
        p = InnerKISSParser()
        p.feed(bytes.fromhex("C001DB"), 0)
        frames = p.feed(bytes.fromhex("DC02C0"), 1)
        self.assertEqual(frames[0]["payload"], b"\x01\xc0\x02")

    def test_escape_fesc(self):
        p = InnerKISSParser()
        frames = p.feed(bytes.fromhex("C001DBDD02C0"))
        self.assertEqual(frames[0]["payload"], b"\x01\xdb\x02")

    def test_invalid_escape(self):
        p = InnerKISSParser()
        self.assertEqual(p.feed(bytes.fromhex("C001DBB1C0")), [])
        self.assertEqual(p.finish()["invalid_escape"], 1)

    def test_dangling_escape(self):
        p = InnerKISSParser()
        self.assertEqual(p.feed(bytes.fromhex("C001DBC0")), [])
        self.assertEqual(p.finish()["invalid_escape"], 1)

    def test_incomplete_packet(self):
        p = InnerKISSParser()
        self.assertEqual(p.feed(bytes.fromhex("C00102")), [])
        self.assertEqual(p.finish()["incomplete"], 1)

    def test_missing_start(self):
        p = InnerKISSParser()
        self.assertEqual(p.feed(bytes.fromhex("010203C0")), [])

    def test_multiple_packets(self):
        p = InnerKISSParser()
        frames = p.feed(bytes.fromhex("C001C002C0"))
        self.assertEqual(
            [f["payload"] for f in frames],
            [b"\x01", b"\x02"],
        )

    def test_empty_packet(self):
        p = InnerKISSParser()
        self.assertEqual(p.feed(bytes.fromhex("C0C0C0")), [])

    def test_oversized_packet(self):
        p = InnerKISSParser(max_frame_size=2)
        self.assertEqual(p.feed(bytes.fromhex("C0010203C0")), [])
        self.assertEqual(p.finish()["oversized"], 1)

    def test_recovery_after_invalid_escape(self):
        p = InnerKISSParser()
        frames = p.feed(bytes.fromhex("C001DBB1C00203C0"))
        self.assertEqual(frames[0]["payload"], b"\x02\x03")

    def test_finish_resets_state(self):
        p = InnerKISSParser()
        p.feed(bytes.fromhex("C00102"))
        p.finish()
        self.assertEqual(p.feed(bytes.fromhex("03C0")), [])

    def test_original_chunks_preserved(self):
        messages = [
            {"payload_hex": "c00102", "metadata": {}},
            {"payload_hex": "03c0", "metadata": {}},
        ]

        recovered, stats = reconstruct(messages)

        self.assertEqual(messages[0]["payload_hex"], "c00102")
        self.assertEqual(messages[1]["payload_hex"], "03c0")
        self.assertEqual(recovered[0]["payload_hex"], "010203")
        self.assertEqual(stats["complete"], 1)

        analysis = recovered[0]["metadata"]["transport_analysis"]

        self.assertFalse(analysis["integrity_verified"])
        self.assertFalse(analysis["identity_verified"])

    def test_separate_runs_not_combined(self):
        first, _ = reconstruct([
            {"payload_hex": "c00102", "metadata": {}},
        ])

        second, _ = reconstruct([
            {"payload_hex": "03c0", "metadata": {}},
        ])

        self.assertEqual(first, [])
        self.assertEqual(second, [])

    def test_candidate_publishable_but_unverified(self):
        from app.message_verification import classify

        messages = [{
            "payload_hex": "c0010203c0",
            "decode_status": "decoded",
            "protocol": "SATYAML.LILACSAT-1",
            "metadata": {},
        }]

        recovered, _ = reconstruct(messages)
        result = classify(recovered[0])

        self.assertEqual(
            result["publication_status"],
            "unverified_eligible",
        )
        self.assertEqual(result["integrity_status"], "unknown")


if __name__ == "__main__":
    unittest.main()
