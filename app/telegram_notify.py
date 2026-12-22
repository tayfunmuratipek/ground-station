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


def message_url(base_url, message_id):
    from urllib.parse import urlencode

    identifier = str(message_id)
    if not identifier.startswith("msg-"):
        identifier = f"msg-{identifier}"

    return (
        base_url.rstrip("/")
        + "/message.html?"
        + urlencode({"id": identifier})
    )


def format_message(message, base_url, *, limit=1000):
    import re

    satellite = message.get("satellite") or {}
    observation = message.get("observation") or {}

    name = satellite.get("name") or "Unknown satellite"
    lines = [f"🛰 {name}", ""]

    norad = satellite.get("norad_id")
    if norad is not None:
        lines.append(f"NORAD: {norad}")

    frequency = message.get("frequency_hz")
    if isinstance(frequency, (int, float)):
        lines.append(f"Frequency: {frequency / 1e6:.6f} MHz")

    for key, label in (
        ("modulation", "Modulation"),
        ("protocol", "Protocol"),
        ("received_at", "Received"),
    ):
        value = message.get(key)
        if value is not None and value != "":
            if key == "received_at":
                try:
                    value = datetime.fromisoformat(value).astimezone(
                        timezone.utc
                    ).strftime("%Y-%m-%d %H:%M:%S UTC")
                except (ValueError, TypeError):
                    pass
            lines.append(f"{label}: {value}")

    content = str(message.get("decoded_message") or "").strip()
    payload = str(message.get("payload_hex") or "").strip()

    if content and (
        (payload and content.upper() == payload.upper())
        or (
            len(content) >= 16
            and re.fullmatch(r"[0-9a-fA-F]+", content)
        )
    ):
        content = "Binary frame decoded."

    if content:
        lines.extend(["", "📡 Reception", content])

    if observation.get("label"):
        lines.extend(["", f'Observation: {observation["label"]}'])

    quality = observation.get("quality")
    science = observation.get("science_value")

    if quality is not None or science is not None:
        lines.append("")

    if quality is not None:
        lines.append(f"Quality score: {quality}")

    if science is not None:
        lines.append(f"Science score: {science}")

    url = message_url(base_url, message["id"])
    footer = "\n\n🔗 Full reception record\n" + url

    body = "\n".join(lines)

    # Count UTF-16 units conservatively for Telegram.
    available = limit - len(footer.encode("utf-16-le")) // 2

    if available < 4:
        raise ValueError("Notification URL exceeds text limit")

    encoded = body.encode("utf-16-le")

    if len(encoded) // 2 > available:
        body = encoded[:(available - 1) * 2].decode(
            "utf-16-le", errors="ignore"
        ).rstrip() + "…"

    return body + footer


def verified_media(message):
    import base64
    import hashlib

    media = message.get("media") or []
    product = message.get("_product")

    if not media and not product:
        return None

    if len(media) != 1 or not isinstance(product, str):
        raise ValueError("Invalid publication media")

    data = base64.b64decode(product, validate=True)
    item = media[0]

    if item.get("size_bytes") != len(data):
        raise ValueError("Media size mismatch")

    digest = hashlib.sha256(data).hexdigest()

    if item.get("path") != f"media/{digest}.png":
        raise ValueError("Media hash mismatch")

    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Invalid PNG signature")

    return data
