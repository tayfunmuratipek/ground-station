"""Publish approved reception metadata and acknowledge it after Pages readback."""

import argparse
import base64
from app.live_media import attachment
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from app.public_export import ARCHIVE_PAGE_SIZE, public_message, public_telemetry, read_messages, write_json


PUBLIC_PATH = Path("web/data/public")
PAGE = re.compile(r"(\d{4}-\d{2}-\d{2})/page-\d+-([a-f0-9]{64})\.json")
BATCH = re.compile(r"[a-f0-9]{32}")
POLL_SECONDS = 60
HEARTBEAT_SECONDS = 900
STATION_PATH = PUBLIC_PATH / "station.json"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(path.read_bytes())


def load_index(data):
    index = json.loads(data)
    if index.get("schema_version") != 2 or not isinstance(index.get("pages"), list):
        raise ValueError("Publisher requires the version 2 archive index")
    paths = {}
    for entry in index["pages"]:
        path = entry["path"]
        if not PAGE.fullmatch(path) or path in paths:
            raise ValueError(f"Invalid archive page entry: {path}")
        paths[path] = entry
    return paths


def page_messages(path, data):
    match = PAGE.fullmatch(path)
    if match is None or digest(data) != match[2]:
        raise ValueError(f"Archive page hash mismatch: {path}")
    page = json.loads(data)
    if page.get("date") != match[1] or page.get("schema_version") != 1:
        raise ValueError(f"Invalid archive page: {path}")
    return page["messages"]


def pass_window(row):
    """Use the target's pass even when the receiver splits it into sessions."""
    when = datetime.fromisoformat(row["captured_at"]).timestamp()
    for task in json.loads(row["tasks"] or "[]"):
        if str(task.get("norad_id")) != str(row["norad_id"]):
            continue
        try:
            rise, end = [datetime.fromisoformat(task[k]).timestamp() for k in ("rise_at", "set_at")]
        except (KeyError, ValueError, TypeError):
            continue
        if rise <= when <= end:
            return [int(rise), int(end)]
    return [int(datetime.fromisoformat(row[k]).timestamp()) for k in ("planned_start_at", "planned_end_at")]


def dashboard_passes(previous, added, *, limit=10):
    """Maintain satellite passes independently of the 50-message rolling feed."""
    groups = list(previous)
    seen = {item["id"] for group in groups for item in group["items"]}
    for m in added:
        if m["id"] in seen:
            continue
        seen.add(m["id"])
        sat = m.get("satellite") or {}
        rf = (m.get("telemetry") or {}).get("satellite_id")
        identity = ("rf:" + str(rf).upper() if rf else "norad:" + str(sat["norad_id"])
                    if sat.get("norad_id") else "message:" + m["id"])
        start, end = m.get("pass_window", [0, 0])
        group = next((g for g in groups if g["identity"] == identity
                      and max(start, g["start"]) < min(end, g["end"])), None)
        if group is None:
            group = {"identity": identity, "start": start, "end": end,
                     "name": sat.get("name"), "items": []}
            groups.append(group)
        group["items"].append({k: m[k] for k in (
            "id", "received_at", "archive_page", "frequency_hz", "protocol",
            "decoded_message", "media", "decoder_name", "telemetry", "observation", "content_type", "image_bounds_wgs84", "verification") if k in m})
    def order(item):
        return datetime.fromisoformat(item["received_at"]), item["id"]
    for group in groups:
        group["items"].sort(key=order, reverse=True)
    return sorted(groups, key=lambda g: order(g["items"][0]), reverse=True)[:limit]


def merge_batch(public, batch_id, messages):
    """Add sealed pages and keep existing page URLs valid."""
    registry_path = public / "retractions.json"

    if registry_path.is_file():
        registry = read_json(registry_path)

        if registry.get("schema_version") != 1:
            raise ValueError("Invalid retraction registry version")

        withdrawn = registry.get("messages")

        if not isinstance(withdrawn, dict):
            raise ValueError("Invalid retraction registry")

        conflicts = sorted({
            message["id"] for message in messages
            if message["id"] in withdrawn
        })

        if conflicts:
            raise ValueError(
                "Withdrawn messages cannot be republished: "
                + ", ".join(conflicts)
            )

    archive = public / "messages"
    index_path = archive / "index.json"
    feed_path = public / "latest.json"
    index = load_index(index_path.read_bytes())
    feed = read_json(feed_path)
    days = defaultdict(list)
    for message in messages:
        days[message["received_at"][:10]].append(message)

    locations = {}
    added = []
    new_pages = {}
    for day, entries in days.items():
        wanted = {message["id"]: message for message in entries}
        for path in index:
            if path.startswith(day + "/"):
                for old in page_messages(path, (archive / path).read_bytes()):
                    queued = wanted.get(old["id"])
                    if queued is not None:
                        if any(old.get(key) != value for key, value in queued.items()):
                            raise ValueError(f"Archive ID conflicts with queued message: {old['id']}")
                        locations[old["id"]] = path

        new = [entry for entry in entries if entry["id"] not in locations]
        for offset in range(0, len(new), ARCHIVE_PAGE_SIZE):
            chunk = new[offset:offset + ARCHIVE_PAGE_SIZE]
            label = f"{day}/page-{offset // ARCHIVE_PAGE_SIZE + 1:03d}"
            directory = archive / day
            directory.mkdir(exist_ok=True)
            data = (json.dumps({
                "schema_version": 1, "date": day, "messages": chunk,
            }, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()
            path = f"{label}-{digest(data)}.json"
            (archive / path).write_bytes(data)
            new_pages[path] = {"path": path, "count": len(chunk)}
            for entry in chunk:
                locations[entry["id"]] = path
                added.append({**entry, "archive_page": path})

    # Put new pages before older pages of the same day. Existing page order
    # within each day is retained by the stable sort.
    pages = sorted([*new_pages.values(), *index.values()],
                   key=lambda item: item["path"][:10], reverse=True)
    write_json(index_path, {"schema_version": 2, "pages": pages})
    latest = {message["id"]: message for message in feed["messages"]}
    for message in added:
        if message["id"] in latest:
            raise ValueError(f"Existing feed ID on a different archive day: {message['id']}")
        latest[message["id"]] = message
    passes_path = public / "passes.json"
    if passes_path.is_file():
        prior = read_json(passes_path)["passes"]
    else:
        prior = feed.get("latest_passes")
        if prior is None:
            prior = dashboard_passes([], feed["messages"], limit=None)
    passes = dashboard_passes(prior, added, limit=None)
    write_json(passes_path, {"schema_version": 1, "passes": passes})
    feed["total_passes"] = len(passes)
    feed["total_satellites"] = len({g["identity"] for g in passes})
    feed["latest_passes"] = passes[:10]
    feed["messages"] = sorted(
        latest.values(),
        key=lambda item: (datetime.fromisoformat(item["received_at"]), item["id"]),
        reverse=True,
    )[:ARCHIVE_PAGE_SIZE]
    feed["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    feed["total_messages"] = sum(page["count"] for page in pages)
    if added:
        feed["demo"] = False
        events = [{
            "id": entry["id"], "received_at": entry["received_at"],
            "satellite": entry["satellite"], "frequency_hz": entry["frequency_hz"],
            "modulation": entry["modulation"], "decoded": True, "status": "decoded",
        } for entry in added]
        feed["receptions"] = sorted(
            [*events, *feed.get("receptions", [])],
            key=lambda item: datetime.fromisoformat(item["received_at"]), reverse=True,
        )[:ARCHIVE_PAGE_SIZE]
    write_json(feed_path, feed)
    receipt = public / "publications" / f"{batch_id}.json"
    receipt.parent.mkdir(exist_ok=True)
    write_json(receipt, {"schema_version": 1, "batch_id": batch_id, "messages": locations})


class PublicationQueue:
    def __init__(self, path):
        self.path = Path(path)
        with self.connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS public_publish_batches (
                    id TEXT PRIMARY KEY, attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt INTEGER NOT NULL DEFAULT 0, last_error TEXT,
                    confirmed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS public_publish_queue (
                    message_id INTEGER PRIMARY KEY, message TEXT NOT NULL, batch_id TEXT
                );
                CREATE TABLE IF NOT EXISTS public_publish_auto (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    message_cursor INTEGER NOT NULL
                );
            """)

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _enqueue(connection, rows, *, live=False):
        from app.message_verification import classify

        for row in rows:
            candidate = dict(row)

            if "decode_status" not in candidate or "metadata" not in candidate:
                original = connection.execute(
                    """
                    SELECT decode_status, metadata, message_type, message_content,
                           payload_hex
                    FROM messages
                    WHERE id = ?
                    """,
                    (candidate["id"],),
                ).fetchone()

                if original is None:
                    continue

                candidate["decode_status"] = original["decode_status"]
                candidate["metadata"] = original["metadata"]
                candidate["message_content"] = original["message_content"]
                candidate["message_type"] = original["message_type"]
                candidate["payload_hex"] = original["payload_hex"]

            metadata = candidate.get("metadata") or {}

            if isinstance(metadata, str):
                try:
                    metadata = json.loads(metadata)
                except (ValueError, TypeError):
                    continue

            if not isinstance(metadata, dict):
                continue

            candidate["metadata"] = metadata

            current_verification = classify(candidate)
            current_status = current_verification["publication_status"]
            previous = metadata.get("verification") or {}
            if current_status == "technical_only" or (
                isinstance(previous, dict)
                and previous.get("publication_status") == "technical_only"
                and current_status not in (
                    "unverified_eligible", "raw_transport_eligible"
                )
            ):
                continue

            if live and not metadata.get("content_text"):
                from app.content import interpret
                interpret(candidate)
            text = metadata.get("content_text") or {}
            if text.get("kind") in ("aprs_direct","store_forward"):
                continue
            message = public_message(row, live)

            # A rejected Meteor image must not become a
            # successful public message without its image.
            if (
                candidate.get("decoder") == "satdump"
                and candidate.get("protocol") == "LRPT"
                and "satellite_media" in metadata
            ):
                if (
                    message.get("telemetry", {}).get("type")
                    != "satellite_media"
                    or not message.get("media")
                ):
                    continue
            if text.get("public") is True:
                message.update(decoded_message=text["text"], content_type=text["kind"])
            elif text and live and not message.get("telemetry"):
                message["decoded_message"] = "Text withheld"
                message.pop("payload_hex",None)
            if live:
                payload = row["payload_hex"] if not text or text.get("public") is True else None
                if payload is None:
                    message.pop("payload_hex",None)
                if isinstance(payload, str) and re.fullmatch(
                    r"(?:[0-9a-fA-F]{2})+", payload
                ):
                    message["payload_hex"] = payload.upper()

                    if row["protocol"] == "AX25":
                        from app.ax25_telemetry import information
                        info = information(bytes.fromhex(payload))
                        if info and info.startswith(bytes([3, 240])):
                            body = info[2:].rstrip(bytes([0]))
                            if body and all(32 <= b <= 126 for b in body):
                                if not message.get("telemetry"):
                                    message["decoded_message"] = body.decode("ascii")
                from app.observations import summary
                message["observation"] = summary(candidate,message)
                message["capture_mode"] = "live"
                message["pass_window"] = pass_window(row)
            publication_status = current_verification["publication_status"]

            # Keep machine-readable RF evidence with public frames so a
            # separate contributor can forward only authenticated packets.
            if (
                message.get("payload_hex")
                and current_verification["integrity_status"] == "crc_verified"
                and current_verification["identity_status"] == "consistent"
                and not current_verification["reasons"]
            ):
                message["verification"] = {
                    "publication_status": publication_status,
                    "integrity_status": "crc_verified",
                    "identity_status": "consistent",
                }

            if publication_status in (
                "unverified_eligible", "raw_transport_eligible"
            ):
                payload = candidate.get("payload_hex")

                if not isinstance(payload, str) or not re.fullmatch(
                    r"(?:[0-9a-fA-F]{2})+", payload
                ):
                    continue

                if text and text.get("public") is not True:
                    continue

                for key in (
                    "telemetry", "media", "_product",
                    "content_type", "image_product",
                    "image_optimization", "image_bounds_wgs84",
                    "crc_valid"
                ):
                    message.pop(key, None)

                message["payload_hex"] = payload.upper()
                message["verification"] = {
                    key: current_verification[key]
                    for key in (
                        "publication_status",
                        "integrity_status",
                        "identity_status",
                        "structure_status",
                        "review_status",
                        "review_reasons"
                    )
                    if key in current_verification
                }

                message["decoded_message"] = (
                    "Raw transport data"
                    if publication_status == "raw_transport_eligible"
                    else "Unverified packet candidate"
                ) + f" · {len(payload) // 2} bytes"

                message["observation"] = {
                    "label": "Frame Decoded",
                    "science_value": 0,
                    "quality": 0
                }

            if publication_status in ("morse_eligible", "audio_eligible"):
                from app.audio_verification import evidence

                audio = evidence(candidate)

                if audio is None:
                    continue

                if text and text.get("public") is not True:
                    continue

                for key in (
                    "telemetry", "payload_hex", "_product",
                    "content_type", "image_product",
                    "image_optimization", "image_bounds_wgs84",
                    "crc_valid",
                ):
                    message.pop(key, None)

                message["decoded_message"] = audio["decoded_message"]
                message["audio_classification"] = audio["classification"]
                message["media"] = audio["media"]

                message["verification"] = {
                    key: current_verification[key]
                    for key in (
                        "publication_status",
                        "integrity_status",
                        "identity_status",
                        "structure_status",
                        "review_status",
                        "review_reasons",
                    )
                    if key in current_verification
                }

                message["observation"] = {
                    "label": (
                        "Morse Code Candidate"
                        if publication_status == "morse_eligible"
                        else "Audio Candidate"
                    ),
                    "science_value": 0,
                    "quality": 0,
                }

            # Both automatic and manual publication need
            # the original encoded media payload.
            if message.get("media"):
                blob = metadata.get("satellite_media")

                if not isinstance(blob, str):
                    continue

                try:
                    data = base64.b64decode(blob, validate=True)
                    item = publication_attachment(data, message)

                    if [item] != message["media"]:
                        continue

                except (ValueError, TypeError, KeyError):
                    continue

                message["_product"] = blob
            connection.execute("""
                INSERT OR IGNORE INTO public_publish_queue(message_id, message) VALUES (?, ?)
            """, (row["id"], json.dumps(message, allow_nan=False)))

    def enqueue(self, ids):
        rows = read_messages(self.path, ids, include_payload=False)
        with self.connect() as connection:
            self._enqueue(connection, rows)

    def enroll_new(self):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                "SELECT message_cursor FROM public_publish_auto WHERE singleton = 1"
            ).fetchone()
            if cursor is None:
                connection.execute("""
                    INSERT INTO public_publish_auto
                    SELECT 1, 0
                """)
                return

            rows = connection.execute("""
                SELECT m.id, m.satellite_name, m.norad_id, m.captured_at, m.frequency_hz,
                       m.modulation, m.protocol, m.decoder, m.decoder_version, m.decode_status,
                       m.metadata, m.payload_hex, m.message_content, m.message_type, c.planned_start_at, c.planned_end_at, json_extract(c.metadata, '$.tasks') AS tasks,
                       json_extract(c.metadata, '$.capture_mode') AS capture_mode
                FROM messages m
                LEFT JOIN capture_sessions c ON c.session_key = m.capture_session_key
                WHERE m.decode_status = 'decoded'
                  AND json_extract(c.metadata, '$.capture_mode') = 'live'
                  AND json_extract(m.metadata, '$.crc_valid') IS NOT 0
                  AND json_extract(m.metadata, '$.crc_ok') IS NOT 0
                  AND json_extract(m.metadata, '$.protocol_analysis.structure_valid') IS NOT 0
                  AND COALESCE(json_extract(m.metadata, '$.application_telemetry.identity_status'), '') != 'mismatch'
                  AND (
                      json_extract(m.metadata, '$.verified') IS NOT 0
                      OR (
                          m.decoder IN ('cw', 'audio')
                          AND json_extract(
                              m.metadata,
                              '$.verification.publication_status'
                          ) IN ('morse_eligible', 'audio_eligible')
                      )
                  )
                  AND COALESCE(json_extract(m.metadata,'$.content_text.kind'),'') NOT IN ('aprs_direct','store_forward')
                  AND NOT EXISTS (
                      SELECT 1 FROM public_publish_queue q
                      WHERE q.message_id = m.id
                  )
                ORDER BY
                    CASE WHEN m.id > ? THEN 0 ELSE 1 END,
                    m.id
                LIMIT 500
            """, (cursor["message_cursor"],)).fetchall()
            self._enqueue(connection, (
                row for row in rows
                if row["capture_mode"] == "live" and row["decode_status"] == "decoded"
                and row["id"] is not None
            ), live=True)
            if rows:
                connection.execute(
                    "UPDATE public_publish_auto SET message_cursor = ? WHERE singleton = 1",
                    (rows[-1]["id"],),
                )

    def next_batch(self, now):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            active = connection.execute("""
                SELECT * FROM public_publish_batches WHERE confirmed_at IS NULL
            """).fetchone()
            if active is not None:
                return active if active["next_attempt"] <= now else None

            # Revalidate unassigned messages against current metadata.
            # Assigned batches may already have a remote publication receipt.
            from app.message_verification import classify

            candidates = connection.execute("""
                SELECT q.message_id, q.message AS queued_message,
                       m.*
                FROM public_publish_queue q
                LEFT JOIN messages m ON m.id = q.message_id
                WHERE q.batch_id IS NULL
            """).fetchall()

            rejected = []

            for row in candidates:
                candidate = dict(row)

                try:
                    metadata = json.loads(candidate["metadata"] or "{}")

                    if not isinstance(metadata, dict):
                        raise ValueError("Invalid message metadata")

                    candidate["metadata"] = metadata

                    current_verification = classify(candidate)
                    current_status = current_verification["publication_status"]
                    previous = metadata.get("verification") or {}

                    if current_status == "technical_only" or (
                        isinstance(previous, dict)
                        and previous.get("publication_status") == "technical_only"
                        and current_status not in (
                            "unverified_eligible", "raw_transport_eligible"
                        )
                    ):
                        rejected.append((row["message_id"],))
                        continue

                    queued = json.loads(row["queued_message"])

                    if not isinstance(queued, dict):
                        raise ValueError("Invalid queued message")

                    queued_verification = queued.get("verification") or {}
                    queued_status = queued_verification.get("publication_status")

                    restricted_statuses = {
                        "unverified_eligible",
                        "raw_transport_eligible",
                    }

                    if (
                        current_status in restricted_statuses
                        or queued_status in restricted_statuses
                    ):
                        if queued_status != current_status:
                            raise ValueError("Stale queued verification status")

                        payload = candidate.get("payload_hex")

                        if not isinstance(payload, str) or not re.fullmatch(
                            r"(?:[0-9a-fA-F]{2})+", payload
                        ):
                            raise ValueError("Invalid unverified payload")

                        if queued.get("payload_hex") != payload.upper():
                            raise ValueError("Stale queued payload")

                        for key in (
                            "integrity_status",
                            "identity_status",
                            "structure_status",
                        ):
                            if queued_verification.get(key) != current_verification.get(key):
                                raise ValueError("Stale verification evidence")

                        if any(key in queued for key in (
                            "telemetry", "media", "_product",
                            "content_type", "crc_valid",
                            "image_product", "image_optimization",
                            "image_bounds_wgs84",
                        )):
                            raise ValueError("Unverified interpretation")

                        observation = queued.get("observation") or {}

                        if (
                            observation.get("science_value", 0) != 0
                            or observation.get("readings")
                        ):
                            raise ValueError("Unverified scientific data")

                    from app.audio_verification import AUDIO_STATUSES, evidence

                    if (
                        current_status in AUDIO_STATUSES
                        or queued_status in AUDIO_STATUSES
                    ):
                        if queued_status != current_status:
                            raise ValueError("Stale audio verification status")

                        audio = evidence(candidate)

                        if audio is None:
                            raise ValueError("Invalid received audio evidence")

                        if queued.get("decoded_message") != audio["decoded_message"]:
                            raise ValueError("Stale audio content")

                        if queued.get("audio_classification") != audio["classification"]:
                            raise ValueError("Stale audio classification")

                        if queued.get("media") != audio["media"]:
                            raise ValueError("Stale audio attachment")

                        if queued.get("_product") != metadata.get("satellite_media"):
                            raise ValueError("Stale audio recording")

                        if (
                            (queued.get("satellite") or {}).get("norad_id")
                            != candidate.get("norad_id")
                        ):
                            raise ValueError("Audio identity mismatch")

                        if queued.get("decoder_name") != candidate.get("decoder"):
                            raise ValueError("Audio decoder mismatch")

                        if queued.get("protocol") != candidate.get("protocol"):
                            raise ValueError("Audio protocol mismatch")

                        for key in (
                            "integrity_status",
                            "identity_status",
                            "structure_status",
                            "review_status",
                            "review_reasons",
                        ):
                            if queued_verification.get(key) != current_verification.get(key):
                                raise ValueError("Stale audio verification evidence")

                        if any(key in queued for key in (
                            "telemetry", "payload_hex",
                            "content_type", "crc_valid",
                            "image_product", "image_optimization",
                            "image_bounds_wgs84",
                        )):
                            raise ValueError("Unverified audio interpretation")

                        expected_observation = {
                            "label": (
                                "Morse Code Candidate"
                                if current_status == "morse_eligible"
                                else "Audio Candidate"
                            ),
                            "science_value": 0,
                            "quality": 0,
                        }

                        if queued.get("observation") != expected_observation:
                            raise ValueError("Invalid audio observation")

                    media = queued.get("media")
                    telemetry = queued.get("telemetry") or {}

                    if (
                        candidate.get("decoder") == "satdump"
                        and candidate.get("protocol") == "LRPT"
                        and "satellite_media" in metadata
                    ):
                        if (
                            telemetry.get("type") != "satellite_media"
                            or not media
                        ):
                            raise ValueError("Missing Meteor media")

                        from app.live_media import verified_weather

                        current = base64.b64decode(
                            metadata["satellite_media"],
                            validate=True,
                        )

                        if not verified_weather(current, metadata):
                            raise ValueError("Invalid current Meteor media")

                        if metadata["satellite_media"] != queued.get("_product"):
                            raise ValueError("Stale queued Meteor media")

                        if (
                            (queued.get("satellite") or {}).get("norad_id")
                            != candidate.get("norad_id")
                        ):
                            raise ValueError("Meteor identity mismatch")

                    if media or telemetry.get("type") == "satellite_media":
                        blob = queued.get("_product")

                        if not isinstance(blob, str):
                            raise ValueError("Missing queued media payload")

                        data = base64.b64decode(blob, validate=True)
                        item = publication_attachment(data, queued)

                        if [item] != media:
                            raise ValueError("Queued media integrity mismatch")

                except (ValueError, TypeError, AttributeError, KeyError):
                    rejected.append((row["message_id"],))

            if rejected:
                connection.executemany("""
                    DELETE FROM public_publish_queue
                    WHERE message_id = ? AND batch_id IS NULL
                """, rejected)

            pending = connection.execute("""
                SELECT message_id FROM public_publish_queue WHERE batch_id IS NULL
                ORDER BY message_id LIMIT ?
            """, (ARCHIVE_PAGE_SIZE,)).fetchall()
            if not pending:
                return None
            batch_id = uuid4().hex
            connection.execute("INSERT INTO public_publish_batches(id) VALUES (?)", (batch_id,))
            connection.executemany("""
                UPDATE public_publish_queue SET batch_id = ? WHERE message_id = ?
            """, ((batch_id, row["message_id"]) for row in pending))
            return connection.execute(
                "SELECT * FROM public_publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()

    def messages(self, batch_id):
        with self.connect() as connection:
            rows = connection.execute("""
                SELECT message FROM public_publish_queue WHERE batch_id = ? ORDER BY message_id
            """, (batch_id,)).fetchall()
        return [json.loads(row["message"]) for row in rows]

    def defer(self, batch, now, reason, *, awaiting_pages=False):
        delay = POLL_SECONDS if awaiting_pages else min(1800, POLL_SECONDS * 2 ** min(batch["attempts"], 5))
        with self.connect() as connection:
            connection.execute("""
                UPDATE public_publish_batches
                SET attempts = attempts + ?, next_attempt = ?, last_error = ? WHERE id = ?
            """, (0 if awaiting_pages else 1, now + delay, reason, batch["id"]))

    def status(self):
        with self.connect() as connection:
            rows = connection.execute("""
                SELECT
                    COUNT(*) FILTER (WHERE q.batch_id IS NULL) AS queued,
                    COUNT(*) FILTER (WHERE q.batch_id IS NOT NULL AND b.confirmed_at IS NULL)
                        AS in_flight,
                    COUNT(*) FILTER (WHERE b.confirmed_at IS NOT NULL) AS confirmed
                FROM public_publish_queue AS q
                LEFT JOIN public_publish_batches AS b ON q.batch_id = b.id
            """).fetchone()
            active = connection.execute("""
                SELECT id, attempts, next_attempt, last_error
                FROM public_publish_batches WHERE confirmed_at IS NULL
            """).fetchone()
        return {**rows, "active_batch": dict(active) if active else None}

    def confirm(self, batch_id):
        with self.connect() as connection:
            connection.execute("""
                UPDATE public_publish_batches SET confirmed_at = ?, last_error = NULL WHERE id = ?
            """, (datetime.now(timezone.utc).isoformat(), batch_id))


def git(repository, *args, stdin=None):
    return subprocess.run(
        ["git", "-C", str(repository), *args], check=True, capture_output=True,
        text=True, timeout=120, input=stdin,
        # The worker must return on missing credentials.
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    ).stdout.strip()


def receiver_status(config_path, usb_devices=Path("/sys/bus/usb/devices")):
    active = subprocess.run(
        ["systemctl", "is-active", "--quiet", "ground-station.service"], timeout=5,
    ).returncode == 0
    if not active:
        return "offline", "Capture service is stopped"
    try:
        sdr = read_json(config_path)["sdr"]
    except (OSError, ValueError, KeyError, TypeError):
        return "degraded", "Live capture configuration unavailable"
    if not isinstance(sdr, dict) or sdr.get("enabled") is not True or sdr.get("capture_mode") != "live":
        return "degraded", "Live capture is disabled"
    for vendor in usb_devices.glob("*/idVendor"):
        try:
            if vendor.read_text().strip() == "0bda" and vendor.with_name("idProduct").read_text().strip() == "2838":
                return "online", "Live capture service active · SDR detected"
        except OSError:
            continue
    return "offline", "RTL-SDR USB device not detected"


def publish_receiver_status(cache, status, detail, now, db_path=None):
    git(cache, "fetch", "--no-tags", "origin", "refs/heads/main")
    revision = git(cache, "rev-parse", "FETCH_HEAD")
    station = json.loads(git(cache, "show", f"{revision}:{STATION_PATH.as_posix()}"))
    previous = station.get("receiver", {})
    try:
        age = (now - datetime.fromisoformat(previous["checked_at"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        age = HEARTBEAT_SECONDS
    if (previous.get("status"), previous.get("detail")) == (status, detail) and 0 <= age < HEARTBEAT_SECONDS and (not db_path or station.get("observation_rates")):
        return
    checked_at = now.isoformat(timespec="seconds")
    station["receiver"] = {"status": status, "detail": detail, "checked_at": checked_at}
    station["updated_at"] = checked_at
    if db_path:
        from app.public_journal import observation_rates
        from contextlib import closing
        station.pop("observation_rates",None)
        try:
            with closing(sqlite3.connect(Path(db_path).resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
                station["observation_rates"] = observation_rates(db,now)
        except (sqlite3.Error,ValueError,OSError) as exc:
            print(f"Observation summary deferred ({type(exc).__name__})",flush=True)
    with tempfile.TemporaryDirectory(prefix="receiver-status-", dir=cache.parent) as temp:
        checkout = Path(temp) / "tree"
        git(cache, "worktree", "add", "--detach", str(checkout), revision)
        try:
            write_json(checkout / STATION_PATH, station)
            git(checkout, "add", "--", STATION_PATH.as_posix())
            git(checkout, "commit", "-m", "Update ground station receiver status")
            git(checkout, "push", "origin", "HEAD:refs/heads/main")
        finally:
            git(cache, "worktree", "remove", "--force", str(checkout))
    print(f"Receiver status published: {status} ({checked_at})", flush=True)


def publication_attachment(data, message):
    """Apply protocol-specific limits to approved media products."""
    from app.meteor_media import approved_spec

    verification = message.get("verification") or {}

    if (
        message.get("decoder_name") == "cw"
        and message.get("protocol") == "CW"
        and message.get("audio_classification") == "morse_candidate"
        and verification.get("publication_status") == "morse_eligible"
        and verification.get("review_status") == "unverified"
    ):
        return attachment(data, cw_audio=True)

    image = message.get("image_product")

    if isinstance(image, dict) and image.get("algorithm") == "meteor_composite_v1":
        satellite = message.get("satellite") or {}

        if (
            satellite.get("norad_id") not in (57166, 59051)
            or message.get("decoder_name") != "satdump"
            or message.get("protocol") != "LRPT"
            or approved_spec(image) is None
            or message.get("telemetry", {}).get("type") != "satellite_media"
        ):
            raise ValueError("Invalid Meteor composite publication")

        from app.meteor_media import verified_composite

        # Validate published pixels and dimensions independently.
        # CADU evidence was checked by public export.
        validation_meta = {
            "image_product": image,
        }

        if "image_optimization" in message:
            validation_meta["image_optimization"] = (
                message["image_optimization"]
            )

        if not verified_composite(
            data, validation_meta, require_cadu=False
        ):
            raise ValueError("Invalid Meteor image content")

        return attachment(data, meteor_composite=True)

    if (
        isinstance(image, dict)
        and image.get("kind") in ("msu_mr", "infrared")
    ):
        satellite = message.get("satellite") or {}

        if (
            satellite.get("norad_id") not in (57166, 59051)
            or message.get("decoder_name") != "satdump"
            or message.get("protocol") != "LRPT"
            or message.get("telemetry", {}).get("type") != "satellite_media"
        ):
            raise ValueError("Invalid native Meteor publication")

        from app.live_media import verified_native_product

        validation_meta = {"image_product": image}

        if "image_optimization" in message:
            validation_meta["image_optimization"] = (
                message["image_optimization"]
            )

        if not verified_native_product(data, validation_meta):
            raise ValueError("Invalid native Meteor image content")

        return attachment(data, meteor_native=True)

    return attachment(data)


def prepare_products(public, messages):
    clean = []
    for entry in messages:
        message = dict(entry)
        if "_product" in message:
            data = base64.b64decode(message.pop("_product"),validate=True)
            item = publication_attachment(data, message)
            if [item] != message.get("media"):
                raise ValueError("Media metadata mismatch")
            if public is not None:
                target = public / item["path"]
                if target.is_symlink() or target.parent.is_symlink():
                    raise ValueError("Unsafe media path")
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(data)
        clean.append(message)
    return clean


def push_or_read_receipt(cache, batch_id, messages):
    if not BATCH.fullmatch(batch_id):
        raise ValueError("Invalid publication batch ID")
    git(cache, "fetch", "--no-tags", "origin", "refs/heads/main")
    receipt_path = PUBLIC_PATH / "publications" / f"{batch_id}.json"
    with tempfile.TemporaryDirectory(prefix="publication-", dir=cache.parent) as temp:
        checkout = Path(temp) / "tree"
        git(cache, "worktree", "add", "--detach", str(checkout), "FETCH_HEAD")
        try:
            receipt = checkout / receipt_path
            if not receipt.is_file():
                clean = prepare_products(checkout / PUBLIC_PATH, messages)
                merge_batch(checkout / PUBLIC_PATH, batch_id, clean)
                git(checkout, "add", "--", PUBLIC_PATH.as_posix())
                git(checkout, "commit", "-m", f"Publish ground station batch {batch_id}")
                git(checkout, "push", "origin", "HEAD:refs/heads/main")
            return receipt.read_bytes()
        finally:
            # This worktree is private to the publisher and contains only generated data.
            git(cache, "worktree", "remove", "--force", str(checkout))


def verify_pages(read, batch_id, expected, messages):
    messages = prepare_products(None, messages)
    for entry in messages:
        if entry.get("telemetry",{}).get("type") == "satellite_media":
            for item in entry["media"]:
                if publication_attachment(read(item["path"]), entry) != item:
                    return False
    receipt = read(f"publications/{batch_id}.json")
    if receipt != expected:
        return False
    manifest = json.loads(receipt)
    locations = manifest.get("messages", {})
    if (manifest.get("schema_version") != 1 or manifest.get("batch_id") != batch_id
            or set(locations) != {message["id"] for message in messages}):
        raise ValueError("Receipt does not cover the queued messages")

    index = load_index(read("messages/index.json"))
    messages_by_page = defaultdict(list)
    for message in messages:
        path = locations[message["id"]]
        if path not in index:
            return False
        messages_by_page[path].append(message)
    for path, queued in messages_by_page.items():
        data = read(f"messages/{path}")
        published = {entry["id"]: entry for entry in page_messages(path, data)}
        for message in queued:
            actual = published.get(message["id"], {})
            if any(actual.get(key) != value for key, value in message.items()):
                raise ValueError(f"Published message differs from queued data: {message['id']}")
    return True


def pages_reader(base_url):
    parts = urlsplit(base_url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.query or parts.fragment:
        raise ValueError("Use an HTTPS Pages URL without credentials, query, or fragment")

    def read(path):
        url = f"{base_url.rstrip('/')}/data/public/{path}?verify={time.time_ns()}"
        request = Request(url, headers={"Cache-Control": "no-cache"})
        with urlopen(request, timeout=15) as response:
            data = response.read(8 * 1024 * 1024 + 1)
        if len(data) > 8 * 1024 * 1024:
            raise ValueError("Pages verification response exceeded 8 MiB")
        return data

    return read


def publish_once(queue, cache, read, *, auto_new=False):
    lock_path = queue.path.with_suffix(queue.path.suffix + ".public-publish.lock")
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "publisher already running"
        if auto_new:
            queue.enroll_new()
        now = int(time.time())
        batch = queue.next_batch(now)
        if batch is None:
            return "idle or waiting for retry"
        messages = queue.messages(batch["id"])
        if auto_new and any(
            message.get("capture_mode") != "live"
            for message in messages
        ):
            return "Automatic publication stopped: non-live batch requires operator review"
        try:
            expected = push_or_read_receipt(cache, batch["id"], messages)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            queue.defer(batch, int(time.time()), str(error))
            return f"Git publication deferred for {batch['id']}: {error}"
        try:
            if verify_pages(read, batch["id"], expected, messages):
                queue.confirm(batch["id"])
                return f"Pages confirmed {batch['id']} ({len(messages)} messages)"
            reason = "Pages has not deployed this archive yet"
        except (OSError, ValueError) as error:
            reason = str(error)
        queue.defer(batch, int(time.time()), reason, awaiting_pages=True)
        return f"Waiting for Pages confirmation of {batch['id']}: {reason}"


JOURNAL_REF = "refs/heads/live-journal"


def publish_journal(cache, data):
    """Fast-forward an isolated data branch without redeploying Pages each minute."""
    remote = git(cache, "ls-remote", "origin", JOURNAL_REF)
    parent = []
    if remote:
        git(cache, "fetch", "--no-tags", "origin", JOURNAL_REF)
        parent = ["-p", git(cache, "rev-parse", "FETCH_HEAD")]
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    blob = git(cache, "hash-object", "-w", "--stdin", stdin=payload)
    tree = git(cache, "mktree", stdin=f"100644 blob {blob}\tjournal.json\n")
    revision = git(cache, "commit-tree", tree, *parent, "-m", "Update live station journal")
    git(cache, "push", "origin", f"{revision}:{JOURNAL_REF}")
    git(cache, "update-ref", "refs/journal/last-published", revision)
    print(f"Journal published at {data['generated']} ({revision[:8]})", flush=True)


_next_metadata_publish = 0


def publish_cycle(queue, cache, read, args):
    result = publish_once(queue, cache, read, auto_new=args.auto_new)
    print(result, flush=True)
    if not args.station_config:
        return
    status, detail = receiver_status(args.station_config)
    now = datetime.now(timezone.utc)
    if result == "idle or waiting for retry":
        from app.public_journal import live_planner, snapshot
        try:
            try:
                sdr = read_json(args.station_config)["sdr"]
            except (OSError, ValueError, TypeError, KeyError):
                sdr = {}
            if not isinstance(sdr, dict):
                sdr = {}
            planner = live_planner(audio_review_enabled=sdr.get("audio_review_enabled") is True)
            publish_journal(cache, snapshot(queue.path, now, status, planner=planner,
                                            config_path=args.station_config))
        except (sqlite3.Error, OSError, ValueError, subprocess.SubprocessError) as error:
            if not args.watch:
                raise
            print(f"Journal update deferred ({type(error).__name__})", flush=True)
    global _next_metadata_publish

    if args.auto_new and time.monotonic() >= _next_metadata_publish:
        _next_metadata_publish = time.monotonic() + 300

        try:
            from app.public_metadata import publish_metadata

            publish_metadata(
                queue.path,
                args.station_config,
                cache,
            )

        except (sqlite3.Error, OSError, ValueError,
                KeyError, TypeError, IndexError,
                ArithmeticError,
                subprocess.SubprocessError) as error:

            print(
                f"Metadata publication deferred: {error}",
                flush=True,
            )

    return status, detail


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    enqueue = commands.add_parser("enqueue")
    enqueue.add_argument("message_ids", type=int, nargs="+")
    publish = commands.add_parser("run")
    publish.add_argument("--git-cache", type=Path, required=True, help="Dedicated bare clone")
    publish.add_argument("--pages-url", required=True)
    publish.add_argument("--auto-new", action="store_true", help="Enroll all decoded messages from live captures")
    publish.add_argument("--station-config", type=Path, help="Publish receiver status from this station configuration")
    publish.add_argument("--watch", action="store_true", help="Run again every 60 seconds")
    args = parser.parse_args()
    queue = PublicationQueue(args.db)
    if args.command == "status":
        print(json.dumps(queue.status(), indent=2))
        return
    if args.command == "enqueue":
        queue.enqueue(args.message_ids)
        print("Approved message metadata queued")
        return

    cache = args.git_cache.resolve()
    if git(cache, "rev-parse", "--is-bare-repository") != "true":
        parser.error("--git-cache must be a dedicated bare clone")
    read = pages_reader(args.pages_url)
    next_heartbeat = 0
    last_status = None
    while True:
        started = time.monotonic()
        try:
            status = publish_cycle(queue, cache, read, args)
            if status and (status != last_status or time.monotonic() >= next_heartbeat):
                publish_receiver_status(cache, *status, datetime.now(timezone.utc), queue.path)
                last_status = status
                next_heartbeat = time.monotonic() + HEARTBEAT_SECONDS / 2
        except (sqlite3.Error, OSError, ValueError, subprocess.SubprocessError) as error:
            if not args.watch:
                raise
            print(f"Publisher cycle deferred: {error}", flush=True)
        if not args.watch:
            break
        time.sleep(max(1, POLL_SECONDS - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
