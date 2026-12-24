import json
import unittest
from unittest.mock import Mock, patch

from app.telegram_notify import (
    meaningful_notification,
    deliver_pending,
)
from test_telegram_notify import TelegramQueueTests


class MeaningfulNotificationTests(unittest.TestCase):

    def test_orbcomm_position_rejected(self):
        self.assertFalse(meaningful_notification({
            "telemetry": {"type": "orbcomm_ephemeris"},
            "observation": {"science_value": 15},
        }))

    def test_lora_summary_rejected(self):
        self.assertFalse(meaningful_notification({
            "telemetry": {"type": "lora_frame"},
            "decoded_message": "LoRa SF10 · 88 bytes · CRC verified.",
        }))

    def test_unverified_packets_rejected(self):
        for status in (
            "unverified_eligible",
            "raw_transport_eligible",
            "technical_only",
        ):
            with self.subTest(status=status):
                self.assertFalse(meaningful_notification({
                    "verification": {"publication_status": status},
                    "decoded_message": "AABBCCDD",
                }))

    def test_meaningful_text_accepted(self):
        self.assertTrue(meaningful_notification({
            "decoded_message": "ISTIKBAL GOKLERDEDIR!",
            "observation": {"label": "Meaningful Content"},
        }))

    def test_image_accepted(self):
        self.assertTrue(meaningful_notification({
            "media": [{"path": "media/test.png"}],
        }))

    def test_morse_and_audio_accepted(self):
        for status in ("morse_eligible", "audio_eligible"):
            with self.subTest(status=status):
                self.assertTrue(meaningful_notification({
                    "verification": {
                        "publication_status": status,
                        "review_status": "unverified",
                    },
                    "media": [{"path": "media/test.wav"}],
                }))

    def test_audio_without_attachment_rejected(self):
        self.assertFalse(meaningful_notification({
            "verification": {
                "publication_status": "audio_eligible",
            },
        }))

    def test_science_telemetry_accepted(self):
        self.assertTrue(meaningful_notification({
            "telemetry": {
                "type": "radiation",
                "dose_rate": 0.12,
            },
            "observation": {"science_value": 90},
        }))

    def test_raw_hex_rejected(self):
        self.assertFalse(meaningful_notification({
            "decoded_message": "AABBCCDDEEFF",
            "observation": {"label": "Frame Decoded"},
        }))


class MeaningfulDeliveryTests(TelegramQueueTests):

    def test_pending_raw_message_skipped_permanently(self):
        self.publish(100)
        self.queue.enroll(self.source, self.chats)

        with self.queue.connect() as db:
            db.execute(
                "UPDATE notification_queue SET message = ?",
                (json.dumps({
                    "id": "msg-100",
                    "telemetry": {"type": "orbcomm_ephemeris"},
                }),),
            )

        client = Mock()

        with patch("time.sleep"):
            self.assertEqual(
                deliver_pending(
                    self.queue, client, "https://example.com"
                ),
                (0, 0),
            )

        client.send.assert_not_called()
        self.assertEqual(len(self.queue.pending()), 0)
        self.assertEqual(
            self.queue.enroll(self.source, self.chats), 0
        )

        with self.queue.connect() as db:
            statuses = db.execute(
                "SELECT status FROM notification_queue"
            ).fetchall()

        self.assertEqual(
            [row[0] for row in statuses],
            ["skipped", "skipped"],
        )
