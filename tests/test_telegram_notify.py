import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone, timedelta

from app.telegram_notify import TelegramQueue


class TelegramQueueTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)
        self.source = self.root / "source.db"
        self.target = self.root / "telegram.db"

        self.chats = ["461233627", "5670956755"]
        self.queue = TelegramQueue(self.target)

        with closing(sqlite3.connect(self.source)) as db, db:
            db.executescript("""
                CREATE TABLE public_publish_batches (
                    id TEXT PRIMARY KEY,
                    confirmed_at TEXT
                );

                CREATE TABLE public_publish_queue (
                    message_id INTEGER PRIMARY KEY,
                    batch_id TEXT,
                    message TEXT NOT NULL
                );
            """)

    def publish(self, message_id, confirmed=True, historical=False):
        activation = datetime.fromisoformat(
            self.queue.activation_time()
        )

        offset = -60 if historical else 1

        confirmed_at = (
            activation + timedelta(seconds=offset)
        ).isoformat() if confirmed else None

        batch_id = f"batch-{message_id}"

        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("""
                INSERT INTO public_publish_batches
                VALUES (?, ?)
            """, (batch_id, confirmed_at))

            db.execute("""
                INSERT INTO public_publish_queue
                VALUES (?, ?, ?)
            """, (
                message_id,
                batch_id,
                json.dumps({
                    "id": f"msg-{message_id}",
                    "decoded_message": "Hello from satellite",
                    "observation": {"label": "Meaningful Content"},
                }),
            ))

    def test_historical_messages_ignored(self):
        self.publish(1, historical=True)
        self.assertEqual(self.queue.enroll(self.source, self.chats), 0)

    def test_unconfirmed_messages_ignored(self):
        self.publish(2, confirmed=False)
        self.assertEqual(self.queue.enroll(self.source, self.chats), 0)

    def test_confirmed_message_enrolled_for_both_chats(self):
        self.publish(3)
        self.assertEqual(self.queue.enroll(self.source, self.chats), 2)
        self.assertEqual(len(self.queue.pending()), 2)

    def test_duplicate_enrollment_prevented(self):
        self.publish(4)
        self.assertEqual(self.queue.enroll(self.source, self.chats), 2)
        self.assertEqual(self.queue.enroll(self.source, self.chats), 0)
        self.assertEqual(len(self.queue.pending()), 2)

    def test_enrollment_cursor_pages_shared_confirmation_time(self):
        for message_id in (40, 41, 42):
            self.publish(message_id)
        self.assertEqual(self.queue.enroll(self.source, self.chats, limit=2), 4)
        self.assertEqual(self.queue.enroll(self.source, self.chats, limit=2), 2)
        self.assertEqual(self.queue.enroll(self.source, self.chats, limit=2), 0)
        self.assertEqual(len(self.queue.pending()), 6)

    def test_terminal_rows_keep_identity_without_large_message(self):
        self.publish(43)
        self.queue.enroll(self.source, self.chats)
        self.queue.mark_sent(43, self.chats[0], 123)
        self.queue.mark_skipped(43, self.chats[1])
        with self.queue.connect() as db:
            rows = db.execute("""
                SELECT status, message FROM notification_queue
                ORDER BY status
            """).fetchall()
        self.assertEqual([row["message"] for row in rows], ["{}", "{}"])
        self.assertEqual(self.queue.enroll(self.source, self.chats), 0)
        with self.queue.connect() as db:
            db.execute("""
                UPDATE notification_queue SET message = ? WHERE status = 'sent'
            """, ("x" * 10000,))
        self.assertEqual(self.queue.compact_terminal(), 1)
        self.assertEqual(self.queue.compact_terminal(), 0)

    def test_existing_queue_recovers_cursor_on_upgrade(self):
        self.publish(44)
        self.queue.enroll(self.source, self.chats)
        with self.queue.connect() as db:
            db.execute("""
                DELETE FROM notification_settings
                WHERE key IN ('last_confirmed_at', 'last_message_id')
            """)
        upgraded = TelegramQueue(self.target)
        self.assertEqual(upgraded.enroll(self.source, self.chats), 0)
        self.publish(45)
        self.assertEqual(upgraded.enroll(self.source, self.chats), 2)

    def test_recipients_tracked_independently(self):
        self.publish(5)
        self.queue.enroll(self.source, self.chats)

        self.queue.mark_sent(5, self.chats[0], 123)

        pending = self.queue.pending()

        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["chat_id"], self.chats[1])

    def test_sent_message_not_enrolled_again(self):
        self.publish(6)
        self.queue.enroll(self.source, self.chats)

        for chat in self.chats:
            self.queue.mark_sent(6, chat, 123)

        self.assertEqual(self.queue.enroll(self.source, self.chats), 0)
        self.assertEqual(len(self.queue.pending()), 0)

    def test_retry_respects_next_attempt(self):
        self.publish(7)
        self.queue.enroll(self.source, self.chats)

        future = (
            datetime.now(timezone.utc) + timedelta(minutes=5)
        ).isoformat()

        self.queue.defer(7, self.chats[0], future, "HTTP 429")

        pending = self.queue.pending()

        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["chat_id"], self.chats[1])

    def test_queue_survives_restart(self):
        self.publish(8)
        self.queue.enroll(self.source, self.chats)

        self.queue.mark_sent(8, self.chats[0], 123)

        restarted = TelegramQueue(self.target)

        self.assertEqual(
            restarted.activation_time(),
            self.queue.activation_time(),
        )

        self.assertEqual(len(restarted.pending()), 1)
        self.assertEqual(restarted.enroll(self.source, self.chats), 0)

    def test_later_confirmation_is_enrolled(self):
        self.publish(9, confirmed=False)

        self.assertEqual(self.queue.enroll(self.source, self.chats), 0)

        confirmed_at = (
            datetime.fromisoformat(self.queue.activation_time())
            + timedelta(seconds=1)
        ).isoformat()

        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("""
                UPDATE public_publish_batches
                SET confirmed_at = ?
                WHERE id = 'batch-9'
            """, (confirmed_at,))

        self.assertEqual(self.queue.enroll(self.source, self.chats), 2)


if __name__ == "__main__":
    unittest.main()


class TelegramFormattingTests(unittest.TestCase):

    BASE = "https://example.com/ground-station"

    def message(self):
        return {
            "id": "msg-11803",
            "satellite": {
                "name": "DEKART",
                "norad_id": 46493,
            },
            "frequency_hz": 437000000.0,
            "modulation": "FSK",
            "protocol": "MOBITEX",
            "received_at": "2026-12-22T19:06:28.211000+00:00",
            "decoded_message": "AABBCCDDEEFF0011",
            "payload_hex": "AABBCCDDEEFF0011",
            "observation": {
                "label": "Frame Decoded",
                "quality": 30,
                "science_value": 5,
            },
        }

    def test_real_public_fields(self):
        from app.telegram_notify import format_message

        result = format_message(self.message(), self.BASE)

        for expected in (
            "DEKART",
            "NORAD: 46493",
            "437.000000 MHz",
            "Modulation: FSK",
            "Protocol: MOBITEX",
            "2026-12-22 19:06:28 UTC",
            "Observation: Frame Decoded",
            "Quality score: 30",
            "Science score: 5",
            "Binary frame decoded.",
            "message.html?id=msg-11803",
        ):
            self.assertIn(expected, result)

        self.assertNotIn("AABBCCDDEEFF0011", result)

    def test_missing_norad(self):
        from app.telegram_notify import format_message

        message = self.message()
        message["satellite"]["norad_id"] = None

        result = format_message(message, self.BASE)
        self.assertNotIn("NORAD:", result)

    def test_meaningful_content_preserved(self):
        from app.telegram_notify import format_message

        message = self.message()
        message["decoded_message"] = (
            "Satellite-reported position: 17.806, -1.49011"
        )

        result = format_message(message, self.BASE)
        self.assertIn(message["decoded_message"], result)

    def test_long_caption_preserves_link(self):
        from app.telegram_notify import format_message

        message = self.message()
        message["decoded_message"] = "Satellite telemetry " * 200

        result = format_message(message, self.BASE)

        self.assertLessEqual(
            len(result.encode("utf-16-le")) // 2, 1000
        )
        self.assertTrue(result.endswith(
            "message.html?id=msg-11803"
        ))

    def test_unicode_caption_limit(self):
        from app.telegram_notify import format_message

        message = self.message()
        message["decoded_message"] = "🛰" * 2000

        result = format_message(message, self.BASE)

        self.assertLessEqual(
            len(result.encode("utf-16-le")) // 2, 1000
        )

    def test_no_media(self):
        from app.telegram_notify import verified_media

        self.assertIsNone(verified_media(self.message()))

    def test_real_published_media(self):
        import base64
        import hashlib
        from app.telegram_notify import verified_media

        root = Path(__file__).resolve().parents[1]
        images = root / "web/data/public/media"

        path = next(images.glob("*.png"), None)
        self.assertIsNotNone(path)

        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()

        message = self.message()
        message["media"] = [{
            "path": f"media/{digest}.png",
            "size_bytes": len(data),
        }]
        message["_product"] = base64.b64encode(data).decode()

        self.assertEqual(verified_media(message), data)

        message["media"][0]["size_bytes"] += 1

        with self.assertRaises(ValueError):
            verified_media(message)

        message["media"][0]["size_bytes"] = len(data)
        message["media"][0]["path"] = "media/invalid.png"

        with self.assertRaises(ValueError):
            verified_media(message)

    def test_missing_media_payload_rejected(self):
        from app.telegram_notify import verified_media

        message = self.message()
        message["media"] = [{"path": "media/test.png"}]

        with self.assertRaises(ValueError):
            verified_media(message)


class TelegramAPITests(TelegramQueueTests):

    def test_text_delivery(self):
        from unittest.mock import patch
        from app.telegram_notify import TelegramClient

        client = TelegramClient("test-token")

        message = {
            "id": "msg-100",
            "satellite": {"name": "TEST SAT"},
            "decoded_message": "Telemetry received",
                        "observation": {"label": "Meaningful Content"},
        }

        with patch.object(client, "request", return_value=123) as request:
            self.assertEqual(
                client.send("123", message, "https://example.com"),
                123,
            )

        method, fields = request.call_args.args

        self.assertEqual(method, "sendMessage")
        self.assertEqual(fields["chat_id"], "123")
        self.assertIn("TEST SAT", fields["text"])

    def test_photo_delivery(self):
        import struct
        from unittest.mock import patch
        from app.telegram_notify import TelegramClient

        client = TelegramClient("test-token")

        data = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">II", 1000, 1000)
        )

        message = {
            "id": "msg-101",
            "satellite": {"name": "METEOR-M2 3"},
        }

        with patch(
            "app.telegram_notify.verified_media",
            return_value=data,
        ), patch.object(
            client, "request", return_value=124
        ) as request:
            client.send("123", message, "https://example.com")

        self.assertEqual(request.call_args.args[0], "sendPhoto")
        self.assertEqual(
            request.call_args.kwargs["attachment"][2], data
        )

    def test_large_image_sent_as_document(self):
        import struct
        from unittest.mock import patch
        from app.telegram_notify import TelegramClient

        client = TelegramClient("test-token")

        data = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">II", 1000, 15000)
        )

        message = {
            "id": "msg-102",
            "satellite": {"name": "METEOR-M2 4"},
        }

        with patch(
            "app.telegram_notify.verified_media",
            return_value=data,
        ), patch.object(
            client, "request", return_value=125
        ) as request:
            client.send("123", message, "https://example.com")

        self.assertEqual(request.call_args.args[0], "sendDocument")

    def test_http_success(self):
        from unittest.mock import patch, MagicMock
        from app.telegram_notify import TelegramClient

        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"ok":true,"result":{"message_id":456}}'
        )

        with patch(
            "urllib.request.urlopen", return_value=response
        ):
            result = TelegramClient("test-token").request(
                "sendMessage", {"chat_id": "123", "text": "Test"}
            )

        self.assertEqual(result, 456)

    def test_network_error_does_not_expose_token(self):
        from unittest.mock import patch
        from urllib.error import URLError
        from app.telegram_notify import TelegramClient, TelegramError

        with patch(
            "urllib.request.urlopen",
            side_effect=URLError("secret-test-token"),
        ):
            with self.assertRaises(TelegramError) as error:
                TelegramClient("secret-test-token").request(
                    "sendMessage", {}
                )

        self.assertNotIn("secret-test-token", str(error.exception))

    def test_http_429(self):
        import io
        from unittest.mock import patch
        from urllib.error import HTTPError
        from app.telegram_notify import TelegramClient, TelegramError

        error = HTTPError(
            "https://example.com",
            429,
            "Too Many Requests",
            {},
            io.BytesIO(
                b'{"ok":false,"parameters":{"retry_after":60}}'
            ),
        )

        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(TelegramError) as caught:
                TelegramClient("test-token").request("sendMessage", {})

        self.assertEqual(caught.exception.retry_after, 60)

    def test_retry_backoff(self):
        from app.telegram_notify import retry_delay

        self.assertEqual(retry_delay(0), 15)
        self.assertEqual(retry_delay(1), 30)
        self.assertEqual(retry_delay(2), 60)
        self.assertEqual(retry_delay(100), 3600)
        self.assertEqual(retry_delay(0, 120), 121)

    def test_successful_delivery_updates_queue(self):
        from unittest.mock import Mock, patch
        from app.telegram_notify import deliver_pending

        self.publish(20)
        self.queue.enroll(self.source, self.chats)

        client = Mock()
        client.send.return_value = 456

        with patch("time.sleep"):
            result = deliver_pending(
                self.queue, client, "https://example.com"
            )

        self.assertEqual(result, (2, 0))
        self.assertEqual(len(self.queue.pending()), 0)
        self.assertEqual(client.send.call_count, 2)

    def test_failed_recipient_does_not_block_other(self):
        from unittest.mock import Mock, patch
        from app.telegram_notify import deliver_pending, TelegramError

        self.publish(21)
        self.queue.enroll(self.source, self.chats)

        client = Mock()
        client.send.side_effect = [
            TelegramError("Network error"),
            456,
        ]

        with patch("time.sleep"):
            result = deliver_pending(
                self.queue, client, "https://example.com"
            )

        self.assertEqual(result, (1, 1))

        with self.queue.connect() as db:
            statuses = db.execute("""
                SELECT status FROM notification_queue
                ORDER BY chat_id
            """).fetchall()

        self.assertEqual(
            [row[0] for row in statuses],
            ["pending", "sent"],
        )

    def test_global_rate_limit_survives_restart(self):
        from unittest.mock import Mock, patch
        from app.telegram_notify import deliver_pending, TelegramError

        self.publish(22)
        self.queue.enroll(self.source, self.chats)

        client = Mock()
        client.send.side_effect = TelegramError(
            "Telegram HTTP 429", retry_after=60
        )

        with patch("time.sleep"):
            result = deliver_pending(
                self.queue, client, "https://example.com"
            )

        self.assertEqual(result, (0, 1))
        self.assertEqual(client.send.call_count, 1)

        restarted = TelegramQueue(self.target)
        self.assertEqual(len(restarted.pending()), 0)


class TelegramWorkerTests(unittest.TestCase):

    def test_disabled_worker(self):
        from unittest.mock import patch
        from app.telegram_notify import main

        args = [
            "telegram_notify",
            "--db", "/nonexistent/source.db",
            "--queue-db", "/nonexistent/queue.db",
            "--pages-url", "https://example.com",
            "--once",
        ]

        with patch("sys.argv", args), patch.dict(
            "os.environ", {"TELEGRAM_ENABLED": "false"},
            clear=True,
        ):
            self.assertEqual(main(), 0)

    def test_missing_configuration(self):
        from unittest.mock import patch
        from app.telegram_notify import main

        args = [
            "telegram_notify",
            "--db", "source.db",
            "--queue-db", "queue.db",
            "--pages-url", "https://example.com",
            "--once",
        ]

        with patch("sys.argv", args), patch.dict(
            "os.environ", {"TELEGRAM_ENABLED": "true"},
            clear=True,
        ):
            self.assertEqual(main(), 1)

    def test_worker_end_to_end(self):
        from unittest.mock import patch
        from app.telegram_notify import main, TelegramClient

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.db"
            target = root / "telegram.db"

            queue = TelegramQueue(target)

            confirmed_at = (
                datetime.fromisoformat(queue.activation_time())
                + timedelta(seconds=1)
            ).isoformat()

            with closing(sqlite3.connect(source)) as db, db:
                db.executescript("""
                    CREATE TABLE public_publish_batches (
                        id TEXT PRIMARY KEY,
                        confirmed_at TEXT
                    );

                    CREATE TABLE public_publish_queue (
                        message_id INTEGER PRIMARY KEY,
                        batch_id TEXT,
                        message TEXT NOT NULL
                    );
                """)

                db.execute(
                    "INSERT INTO public_publish_batches VALUES (?, ?)",
                    ("batch-100", confirmed_at),
                )

                db.execute(
                    "INSERT INTO public_publish_queue VALUES (?, ?, ?)",
                    (100, "batch-100", json.dumps({
                        "id": "msg-100",
                        "satellite": {"name": "TEST SAT"},
                        "decoded_message": "Telemetry received",
                        "observation": {"label": "Meaningful Content"},
                    })),
                )

            args = [
                "telegram_notify",
                "--db", str(source),
                "--queue-db", str(target),
                "--pages-url", "https://example.com",
                "--once",
            ]

            env = {
                "TELEGRAM_ENABLED": "true",
                "TELEGRAM_BOT_TOKEN": "test-token",
                "TELEGRAM_CHAT_IDS": "123,456",
            }

            with patch("sys.argv", args), patch.dict(
                "os.environ", env, clear=True
            ), patch.object(
                TelegramClient, "request", return_value=789
            ) as request, patch("time.sleep"):

                self.assertEqual(main(), 0)
                self.assertEqual(request.call_count, 2)

                self.assertEqual(main(), 0)
                self.assertEqual(request.call_count, 2)

            with queue.connect() as db:
                rows = db.execute("""
                    SELECT chat_id, status, telegram_message_id
                    FROM notification_queue
                    ORDER BY chat_id
                """).fetchall()

            self.assertEqual(
                [tuple(row) for row in rows],
                [
                    ("123", "sent", 789),
                    ("456", "sent", 789),
                ],
            )
