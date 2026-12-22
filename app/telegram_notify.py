"""Persistent Telegram delivery queue for confirmed public messages."""

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class TelegramQueue:
    def __init__(self, path):
        self.path = str(path)

        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS notification_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS notification_queue (
                    message_id INTEGER NOT NULL,
                    chat_id TEXT NOT NULL,
                    batch_id TEXT NOT NULL,
                    message TEXT NOT NULL,
                    confirmed_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt TEXT,
                    last_error TEXT,
                    sent_at TEXT,
                    telegram_message_id INTEGER,
                    PRIMARY KEY (message_id, chat_id)
                );

                CREATE INDEX IF NOT EXISTS notification_pending
                ON notification_queue(status, next_attempt);
            """)

            db.execute("""
                INSERT OR IGNORE INTO notification_settings
                (key, value) VALUES ('activation_time', ?)
            """, (utc_now(),))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row

        try:
            with db:
                yield db
        finally:
            db.close()

    def activation_time(self):
        with self.connect() as db:
            return db.execute("""
                SELECT value FROM notification_settings
                WHERE key = 'activation_time'
            """).fetchone()[0]

    def enroll(self, source_path, chat_ids):
        from pathlib import Path

        uri = Path(source_path).resolve().as_uri() + "?mode=ro"
        source = sqlite3.connect(uri, uri=True, timeout=5)
        source.row_factory = sqlite3.Row

        try:
            rows = source.execute("""
                SELECT q.message_id, q.batch_id,
                       q.message, b.confirmed_at
                FROM public_publish_queue q
                JOIN public_publish_batches b
                    ON b.id = q.batch_id
                WHERE b.confirmed_at IS NOT NULL
                  AND b.confirmed_at > ?
                ORDER BY b.confirmed_at, q.message_id
            """, (self.activation_time(),)).fetchall()
        finally:
            source.close()

        inserted = 0

        with self.connect() as db:
            for row in rows:
                for chat_id in chat_ids:
                    result = db.execute("""
                        INSERT OR IGNORE INTO notification_queue (
                            message_id, chat_id, batch_id,
                            message, confirmed_at
                        ) VALUES (?, ?, ?, ?, ?)
                    """, (
                        row["message_id"],
                        str(chat_id),
                        row["batch_id"],
                        row["message"],
                        row["confirmed_at"],
                    ))

                    inserted += result.rowcount

        return inserted

    def pending(self, limit=20):
        with self.connect() as db:
            return db.execute("""
                SELECT * FROM notification_queue
                WHERE status = 'pending'
                  AND (
                    next_attempt IS NULL
                    OR next_attempt <= ?
                  )
                ORDER BY confirmed_at, message_id, chat_id
                LIMIT ?
            """, (utc_now(), limit)).fetchall()

    def mark_sent(self, message_id, chat_id, telegram_message_id):
        with self.connect() as db:
            db.execute("""
                UPDATE notification_queue
                SET status = 'sent',
                    attempts = attempts + 1,
                    sent_at = ?,
                    telegram_message_id = ?,
                    last_error = NULL,
                    next_attempt = NULL
                WHERE message_id = ? AND chat_id = ?
                  AND status = 'pending'
            """, (
                utc_now(),
                telegram_message_id,
                message_id,
                str(chat_id),
            ))

    def defer(self, message_id, chat_id, next_attempt, reason):
        with self.connect() as db:
            db.execute("""
                UPDATE notification_queue
                SET attempts = attempts + 1,
                    next_attempt = ?,
                    last_error = ?
                WHERE message_id = ? AND chat_id = ?
                  AND status = 'pending'
            """, (
                next_attempt,
                reason,
                message_id,
                str(chat_id),
            ))
