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
                json.dumps({"id": f"msg-{message_id}"}),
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
