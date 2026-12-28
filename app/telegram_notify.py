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
            last = db.execute("""
                SELECT confirmed_at, message_id FROM notification_queue
                ORDER BY confirmed_at DESC, message_id DESC LIMIT 1
            """).fetchone()
            activation = db.execute("""
                SELECT value FROM notification_settings
                WHERE key = 'activation_time'
            """).fetchone()[0]
            db.execute("""
                INSERT OR IGNORE INTO notification_settings (key, value)
                VALUES ('last_confirmed_at', ?)
            """, (last["confirmed_at"] if last else activation,))
            db.execute("""
                INSERT OR IGNORE INTO notification_settings (key, value)
                VALUES ('last_message_id', ?)
            """, (str(last["message_id"] if last else 0),))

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

    def compact_terminal(self, limit=20):
        """Discard old attachments after delivery while retaining deduplication keys."""
        with self.connect() as db:
            rowids = [row[0] for row in db.execute("""
                SELECT rowid FROM notification_queue
                WHERE status IN ('sent', 'skipped') AND length(message) > 2
                LIMIT ?
            """, (limit,))]
            if rowids:
                db.executemany("""
                    UPDATE notification_queue SET message = '{}' WHERE rowid = ?
                """, ((rowid,) for rowid in rowids))
            return len(rowids)

    def enroll(self, source_path, chat_ids, limit=10):
        from pathlib import Path

        with self.connect() as db:
            settings = dict(db.execute("SELECT key, value FROM notification_settings"))
        last_confirmed = settings["last_confirmed_at"]
        last_id = int(settings["last_message_id"])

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
                  AND (b.confirmed_at > ? OR
                       (b.confirmed_at = ? AND q.message_id > ?))
                ORDER BY b.confirmed_at, q.message_id
                LIMIT ?
            """, (last_confirmed, last_confirmed, last_id, limit)).fetchall()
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
            if rows:
                db.execute("""
                    UPDATE notification_settings SET value = ?
                    WHERE key = 'last_confirmed_at'
                """, (rows[-1]["confirmed_at"],))
                db.execute("""
                    UPDATE notification_settings SET value = ?
                    WHERE key = 'last_message_id'
                """, (str(rows[-1]["message_id"]),))

        return inserted

    def pause_until(self, timestamp):
        with self.connect() as db:
            db.execute("""
                INSERT INTO notification_settings (key, value)
                VALUES ('pause_until', ?)
                ON CONFLICT(key) DO UPDATE SET value =
                    MAX(value, excluded.value)
            """, (timestamp,))

    def pending(self, limit=20):
        with self.connect() as db:
            return db.execute("""
                SELECT * FROM notification_queue
                WHERE status = 'pending'
                  AND NOT EXISTS (
                    SELECT 1 FROM notification_settings
                    WHERE key = 'pause_until' AND value > ?
                  )
                  AND (
                    next_attempt IS NULL
                    OR next_attempt <= ?
                  )
                ORDER BY confirmed_at, message_id, chat_id
                LIMIT ?
            """, (utc_now(), utc_now(), limit)).fetchall()

    def mark_sent(self, message_id, chat_id, telegram_message_id):
        with self.connect() as db:
            db.execute("""
                UPDATE notification_queue
                SET status = 'sent',
                    message = '{}',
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

    def mark_skipped(self, message_id, chat_id):
        with self.connect() as db:
            db.execute("""
                UPDATE notification_queue
                SET status = 'skipped',
                    message = '{}',
                    next_attempt = NULL,
                    last_error = 'Filtered: non-meaningful reception'
                WHERE message_id = ? AND chat_id = ?
                  AND status = 'pending'
            """, (message_id, str(chat_id)))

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

    verification = message.get("verification") or {}
    status = verification.get("publication_status")

    if status == "morse_eligible":
        lines.extend(["⚠️ UNVERIFIED · PARTIAL", ""])
    elif status == "audio_eligible":
        lines.extend(["⚠️ UNVERIFIED · AUDIO", ""])
    elif status == "unverified_eligible":
        lines.extend(["⚠️ UNVERIFIED", ""])
    elif status == "raw_transport_eligible":
        lines.extend(["⚠️ UNVERIFIED · RAW TRANSPORT", ""])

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


class TelegramError(Exception):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class TelegramClient:
    def __init__(self, token, timeout=30):
        if not token:
            raise ValueError("Telegram bot token is missing")

        self.token = token
        self.timeout = timeout

    def request(self, method, fields, attachment=None):
        import json
        import uuid
        from urllib.request import Request, urlopen
        from urllib.error import HTTPError, URLError

        url = f"https://api.telegram.org/bot{self.token}/{method}"

        if attachment is None:
            body = json.dumps(fields).encode("utf-8")
            content_type = "application/json"
        else:
            field, filename, data = attachment
            boundary = uuid.uuid4().hex
            parts = []

            for key, value in fields.items():
                parts.append(
                    (
                        f"--{boundary}\r\n"
                        f'Content-Disposition: form-data; name="{key}"\r\n'
                        f"\r\n{value}\r\n"
                    ).encode("utf-8")
                )

            parts.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{field}"; '
                    f'filename="{filename}"\r\n'
                    f"Content-Type: {__import__('mimetypes').guess_type(filename)[0] or 'application/octet-stream'}\r\n\r\n"
                ).encode("utf-8")
            )

            parts.extend([
                data,
                f"\r\n--{boundary}--\r\n".encode("utf-8"),
            ])

            body = b"".join(parts)
            content_type = f"multipart/form-data; boundary={boundary}"

        request = Request(
            url,
            data=body,
            headers={"Content-Type": content_type},
            method="POST",
        )

        try:
            with urlopen(request, timeout=self.timeout) as response:
                result = json.loads(response.read())

        except HTTPError as exc:
            try:
                result = json.loads(exc.read())
            except (ValueError, OSError):
                result = {}
            finally:
                exc.close()

            retry_after = (
                result.get("parameters") or {}
            ).get("retry_after")

            raise TelegramError(
                f"Telegram HTTP {exc.code}",
                retry_after=retry_after,
            ) from None

        except (URLError, TimeoutError, OSError):
            raise TelegramError(
                "Telegram network error"
            ) from None

        except ValueError:
            raise TelegramError(
                "Invalid Telegram response"
            ) from None

        if not isinstance(result, dict):
            raise TelegramError("Invalid Telegram response")

        if result.get("ok") is not True:
            raise TelegramError(
                f'Telegram API error {result.get("error_code", "unknown")}',
                retry_after=(
                    result.get("parameters") or {}
                ).get("retry_after"),
            )

        message_id = (result.get("result") or {}).get("message_id")

        if not isinstance(message_id, int):
            raise TelegramError("Missing Telegram message ID")

        return message_id

    @staticmethod
    def photo_compatible(data):
        import struct

        if len(data) < 24 or len(data) > 10_000_000:
            return False

        if data[12:16] != b"IHDR":
            return False

        width, height = struct.unpack(">II", data[16:24])

        if not width or not height:
            return False

        return (
            width + height <= 10000
            and max(width, height) / min(width, height) <= 20
        )

    def send(self, chat_id, message, base_url):
        status = (message.get("verification") or {}).get(
            "publication_status"
        )

        if status in ("morse_eligible", "audio_eligible"):
            import base64
            import hashlib
            from app.live_media import product_type, CW_AUDIO_LIMIT

            verification = message.get("verification") or {}

            cw_audio = (
                status == "morse_eligible"
                and message.get("decoder_name") == "cw"
                and message.get("protocol") == "CW"
                and message.get("audio_classification") == "morse_candidate"
                and verification.get("review_status") == "unverified"
            )

            blob_limit = (
                4 * ((CW_AUDIO_LIMIT + 2) // 3)
                if cw_audio else 5600000
            )

            items = message.get("media") or []

            if len(items) != 1:
                raise ValueError("Missing audio attachment")

            blob = message.get("_product")

            if not isinstance(blob, str) or len(blob) > blob_limit:
                raise ValueError("Invalid audio payload")

            data = base64.b64decode(blob, validate=True)

            if product_type(data, cw_audio=cw_audio) != "wav":
                raise ValueError("Invalid WAV attachment")

            digest = hashlib.sha256(data).hexdigest()

            if (
                items[0].get("path") != f"media/{digest}.wav"
                or items[0].get("size_bytes") != len(data)
            ):
                raise ValueError("Audio attachment mismatch")

            return self.request(
                "sendDocument",
                {
                    "chat_id": str(chat_id),
                    "caption": format_message(
                        message, base_url, limit=1000
                    ),
                },
                attachment=(
                    "document",
                    f'{message["id"]}.wav',
                    data,
                ),
            )

        media = verified_media(message)

        if media is None:
            return self.request(
                "sendMessage",
                {
                    "chat_id": str(chat_id),
                    "text": format_message(
                        message, base_url, limit=4000
                    ),
                    "link_preview_options": {
                        "is_disabled": True
                    },
                },
            )

        caption = format_message(
            message, base_url, limit=1000
        )

        filename = f'{message["id"]}.png'

        if self.photo_compatible(media):
            method = "sendPhoto"
            field = "photo"
        else:
            method = "sendDocument"
            field = "document"

        return self.request(
            method,
            {
                "chat_id": str(chat_id),
                "caption": caption,
            },
            attachment=(field, filename, media),
        )


def retry_delay(attempts, retry_after=None):
    delay = min(3600, 15 * (2 ** min(max(attempts, 0), 8)))

    if isinstance(retry_after, (int, float)):
        delay = max(delay, retry_after + 1)

    return delay


def meaningful_notification(message):
    """Select meaningful public receptions for Telegram only."""
    if not isinstance(message, dict):
        return False

    verification = message.get("verification") or {}
    observation = message.get("observation") or {}
    telemetry = message.get("telemetry") or {}

    status = verification.get("publication_status")
    label = observation.get("label")
    telemetry_type = telemetry.get("type")

    if status in (
        "unverified_eligible",
        "raw_transport_eligible",
        "technical_only",
    ):
        return False

    media = message.get("media") or []

    if status in ("morse_eligible", "audio_eligible"):
        return any(
            str(item.get("path", "")).lower().endswith(".wav")
            for item in media
        )

    if verification.get("review_status") == "unverified":
        return False

    if any(
        str(item.get("path", "")).lower().endswith(".png")
        for item in media
    ):
        return True

    if telemetry_type in (
        "orbcomm_ephemeris",
        "lora_frame",
    ):
        return False

    content = str(message.get("decoded_message") or "").strip()

    if label == "Meaningful Content" and content:
        return True

    if telemetry and observation.get("science_value", 0) >= 50:
        return True

    return False


def deliver_pending(queue, client, base_url, limit=20):
    import json
    import time
    from datetime import timedelta

    sent = 0
    failed = 0

    for row in queue.pending(limit):
        try:
            message = json.loads(row["message"])

            if not meaningful_notification(message):
                queue.mark_skipped(
                    row["message_id"],
                    row["chat_id"],
                )
                continue

            telegram_id = client.send(
                row["chat_id"],
                message,
                base_url,
            )

        except (TelegramError, ValueError, KeyError, TypeError) as exc:
            delay = retry_delay(
                row["attempts"],
                getattr(exc, "retry_after", None),
            )

            next_attempt = (
                datetime.now(timezone.utc)
                + timedelta(seconds=delay)
            ).isoformat()

            reason = (
                str(exc)
                if isinstance(exc, TelegramError)
                else "Invalid publication data"
            )

            queue.defer(
                row["message_id"],
                row["chat_id"],
                next_attempt,
                reason,
            )

            failed += 1

            # Respect Telegram-wide flood control.
            if getattr(exc, "retry_after", None) is not None:
                queue.pause_until(next_attempt)
                break

        else:
            queue.mark_sent(
                row["message_id"],
                row["chat_id"],
                telegram_id,
            )

            sent += 1

        # Conservative delivery rate for private chats.
        time.sleep(1.1)

    return sent, failed


def main():
    import argparse
    import logging
    import os
    import time
    import re
    from pathlib import Path

    parser = argparse.ArgumentParser(
        description="Ground Station Telegram notification worker"
    )

    parser.add_argument("--db", required=True)
    parser.add_argument("--queue-db", required=True)
    parser.add_argument("--pages-url", required=True)
    parser.add_argument("--interval", type=float, default=10)
    parser.add_argument("--once", action="store_true")

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    log = logging.getLogger("telegram-notify")

    if os.environ.get("TELEGRAM_ENABLED", "").lower() != "true":
        log.info("Telegram notifications disabled")
        return 0

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()

    chat_ids = list(dict.fromkeys(
        item.strip()
        for item in os.environ.get(
            "TELEGRAM_CHAT_IDS", ""
        ).split(",")
        if item.strip()
    ))

    if not token or not chat_ids:
        log.error("Missing Telegram configuration")
        return 1

    if any(not re.fullmatch(r"-?[0-9]+", item) for item in chat_ids):
        log.error("Invalid Telegram chat configuration")
        return 1

    if args.interval <= 0:
        log.error("Invalid polling interval")
        return 1

    if not Path(args.db).is_file():
        log.error("Publication database not found")
        return 1

    queue = TelegramQueue(args.queue_db)
    client = TelegramClient(token)

    log.info(
        "Telegram worker started: recipients=%d interval=%ss",
        len(chat_ids),
        args.interval,
    )

    log.info(
        "Notification activation time: %s",
        queue.activation_time(),
    )

    while True:
        try:
            queue.compact_terminal()
            enrolled = queue.enroll(args.db, chat_ids)

            sent, failed = deliver_pending(
                queue, client, args.pages_url
            )

            if enrolled or sent or failed:
                log.info(
                    "Telegram cycle: enrolled=%d sent=%d failed=%d",
                    enrolled, sent, failed,
                )

        except sqlite3.Error:
            log.warning("Temporary notification database error")

            if args.once:
                return 1

        if args.once:
            return 0

        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
