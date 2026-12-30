import json
from pathlib import Path
import tempfile
import unittest

from scripts.report_satnogs import eligible, form, frame_key, public_frames


class SatnogsReportTests(unittest.TestCase):
    def message(self):
        return {
            "id": "msg-42",
            "received_at": "2026-12-29T10:01:00.123+00:00",
            "satellite": {"name": "TESTSAT", "norad_id": 39430},
            "decoder_name": "gr-satellites",
            "payload_hex": "01020304",
            "verification": {
                "publication_status": "legacy_eligible",
                "integrity_status": "crc_verified",
                "identity_status": "consistent",
            },
        }

    def test_public_unverified_frames_are_forwarded_but_known_bad_are_not(self):
        message = self.message()
        self.assertTrue(eligible(message))
        self.assertTrue(eligible({**message, "verification": {"integrity_status": "unknown"}}))
        self.assertTrue(eligible({key: value for key, value in message.items() if key != "verification"}))
        self.assertFalse(eligible({**message, "verification": {"integrity_status": "failed"}}))
        self.assertFalse(eligible({**message, "verification": {"identity_status": "mismatch"}}))
        self.assertFalse(eligible({**message, "verification": {"publication_status": "technical_only"}}))
        self.assertFalse(eligible({**message, "payload_hex": ""}))
        self.assertFalse(eligible({**message, "satellite": {"norad_id": None}}))
        self.assertFalse(eligible({**message, "decoder_name": "science_beacon"}))

    def test_sids_form_and_repeat_key(self):
        message = self.message()
        fields = form(message, "GS-LPA-001", 28.1, -15.4)
        self.assertEqual(fields["timestamp"], "2026-12-29T10:01:00.123Z")
        self.assertEqual(fields["latitude"], "28.1000N")
        self.assertEqual(fields["longitude"], "15.4000W")
        self.assertEqual(fields["version"], "ground-station-sids-1-verified")
        self.assertEqual(form({**message, "verification": {}}, "kralmurat", 28.1, -15.4)["version"], "ground-station-sids-1-unverified")
        self.assertEqual(frame_key(message), frame_key({**message, "id": "msg-43"}))
        self.assertNotEqual(frame_key(message), frame_key({**message, "payload_hex": "01020305"}))

    def test_public_page_skips_unverified_message(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "index.json").write_text(json.dumps({
                "schema_version": 2, "pages": [{"path": "page.json"}],
            }))
            good = self.message()
            bad = {**good, "verification": {"integrity_status": "failed"}}
            (root / "page.json").write_text(json.dumps({"messages": [bad, good]}))
            self.assertEqual(list(public_frames(root)), [good])

    def test_confirmed_backfill_and_public_page_share_a_frame_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "messages"
            root.mkdir()
            good = self.message()
            (root.parent / "satnogs-backfill.json").write_text(json.dumps({
                "schema_version": 1, "messages": [good],
            }))
            (root / "index.json").write_text(json.dumps({
                "schema_version": 2, "pages": [{"path": "page.json"}],
            }))
            (root / "page.json").write_text(json.dumps({"messages": [good]}))
            self.assertEqual(len({frame_key(message) for message in public_frames(root)}), 1)


if __name__ == "__main__":
    unittest.main()
