import base64
import json
import unittest
from unittest.mock import patch

from app.public_media_recovery import recover_media


class PublicMediaRecoveryTests(unittest.TestCase):

    def setUp(self):
        self.blob = b"synthetic-image-test"
        self.row = {
            "id": 8842,
            "decode_status": "decoded",
            "metadata": json.dumps({
                "satellite_media": base64.b64encode(
                    self.blob
                ).decode("ascii")
            }),
        }

        self.published = {
            "id": "msg-8842",
            "received_at": "2026-12-21T04:15:03.075882+00:00",
        }

        self.item = {
            "path": "media/" + "a" * 64 + ".png",
            "label": "Image",
            "size_bytes": len(self.blob),
        }

        self.fresh = {
            **self.published,
            "media": [self.item],
            "telemetry": {"type": "satellite_media"},
        }

        patches = [
            patch(
                "app.public_media_recovery.classify",
                return_value={"publication_status": "legacy_eligible"},
            ),
            patch(
                "app.public_media_recovery.public_message",
                return_value=self.fresh,
            ),
            patch(
                "app.public_publish.publication_attachment",
                return_value=self.item,
            ),
        ]

        self.mocks = []

        for p in patches:
            self.mocks.append(p.start())
            self.addCleanup(p.stop)

    def test_recover_missing_media(self):
        fields, data = recover_media(self.row, self.published)
        self.assertEqual(fields["media"], [self.item])
        self.assertEqual(data, self.blob)

    def test_empty_media_recoverable(self):
        self.published["media"] = []
        self.assertIsNotNone(
            recover_media(self.row, self.published)
        )

    def test_existing_media_preserved(self):
        self.published["media"] = [self.item]
        self.assertIsNone(
            recover_media(self.row, self.published)
        )

    def test_wrong_message_id_rejected(self):
        self.published["id"] = "msg-8843"
        self.assertIsNone(
            recover_media(self.row, self.published)
        )

    def test_wrong_timestamp_rejected(self):
        self.published["received_at"] = "2026-12-20T00:00:00+00:00"
        self.assertIsNone(
            recover_media(self.row, self.published)
        )

    def test_partial_decode_rejected(self):
        self.row["decode_status"] = "partial"
        self.assertIsNone(
            recover_media(self.row, self.published)
        )

    def test_failed_decode_rejected(self):
        self.row["decode_status"] = "failed"
        self.assertIsNone(
            recover_media(self.row, self.published)
        )

    def test_technical_only_rejected(self):
        self.mocks[0].return_value = {
            "publication_status": "technical_only"
        }
        self.assertIsNone(
            recover_media(self.row, self.published)
        )

    def test_invalid_base64_rejected(self):
        self.row["metadata"] = json.dumps({
            "satellite_media": "!!!invalid!!!"
        })
        self.assertIsNone(
            recover_media(self.row, self.published)
        )

    def test_invalid_metadata_rejected(self):
        self.row["metadata"] = "{invalid"
        self.assertIsNone(
            recover_media(self.row, self.published)
        )

    def test_attachment_mismatch_rejected(self):
        self.mocks[2].return_value = {
            **self.item,
            "size_bytes": 999,
        }
        self.assertIsNone(
            recover_media(self.row, self.published)
        )

    def test_invalid_image_rejected(self):
        self.mocks[2].side_effect = ValueError("Invalid image")
        self.assertIsNone(
            recover_media(self.row, self.published)
        )

    def test_missing_media_rejected(self):
        self.row["metadata"] = "{}"
        self.assertIsNone(
            recover_media(self.row, self.published)
        )

    def test_recovery_is_deterministic(self):
        first = recover_media(self.row, self.published)
        second = recover_media(self.row, self.published)
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
