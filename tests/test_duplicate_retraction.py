import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.public_retraction import (
    verified_duplicate_reception,
    duplicate_original_is_public,
)
from app.public_publish import digest


class DuplicateRetractionTests(unittest.TestCase):

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

        self.db.executescript("""
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY,
                capture_segment_id INTEGER,
                capture_session_key TEXT,
                norad_id INTEGER,
                decoder TEXT,
                decoder_version TEXT,
                message_type TEXT,
                decode_status TEXT,
                payload_hex TEXT,
                metadata TEXT
            );

            CREATE TABLE public_publish_queue (
                message_id INTEGER PRIMARY KEY,
                batch_id TEXT
            );

            CREATE TABLE public_publish_batches (
                id TEXT PRIMARY KEY,
                confirmed_at TEXT
            );

            INSERT INTO public_publish_batches
            VALUES ('confirmed', '2026-12-21T12:00:00Z');

            INSERT INTO public_publish_queue
            VALUES (100, 'confirmed'), (200, 'confirmed');
        """)

        for mid in (100, 200):
            metadata = {"decoder_output_format": "kiss"}

            if mid == 200:
                metadata["duplicate_reception"] = {
                    "original_message_id": 100,
                    "reason": "kiss_reprocessing_timestamp_drift",
                }

            self.db.execute("""
                INSERT INTO messages VALUES (
                    ?, 987, 'session', 55012,
                    'gr-satellites', 'unknown',
                    'kiss_frame', 'decoded', 'AABB', ?
                )
            """, (mid, json.dumps(metadata)))

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.public = Path(self.temp.name)
        archive = self.public / "messages"
        date = "2026-12-21"
        (archive / date).mkdir(parents=True)

        data = (json.dumps({
            "schema_version": 1,
            "date": date,
            "messages": [{
                "id": "msg-100",
                "satellite_name": "CONNECTA T1.2",
                "received_at": "2026-12-21T11:00:00+00:00",
            }],
        }) + "\n").encode()

        page = f"{date}/page-001-{digest(data)}.json"
        (archive / page).write_bytes(data)

        (archive / "index.json").write_text(json.dumps({
            "schema_version": 2,
            "pages": [{"path": page, "count": 1}],
        }))

    def test_valid_duplicate(self):
        self.assertEqual(
            verified_duplicate_reception(self.db, 200), 100
        )

    def test_unmarked_message_rejected(self):
        self.assertIsNone(
            verified_duplicate_reception(self.db, 100)
        )

    def test_missing_original_rejected(self):
        self.db.execute("DELETE FROM messages WHERE id = 100")
        self.assertIsNone(
            verified_duplicate_reception(self.db, 200)
        )

    def test_identity_mismatches_rejected(self):
        cases = {
            "capture_segment_id": 999,
            "capture_session_key": "other-session",
            "norad_id": 99999,
            "decoder": "other-decoder",
            "decoder_version": "different-version",
            "message_type": "other-type",
            "decode_status": "partial",
            "payload_hex": "CCDD",
        }

        for column, value in cases.items():
            with self.subTest(column=column):
                self.db.execute("SAVEPOINT mismatch")
                try:
                    self.db.execute(
                        f"UPDATE messages SET {column} = ? "
                        "WHERE id = 200", (value,)
                    )
                    self.assertIsNone(
                        verified_duplicate_reception(self.db, 200)
                    )
                finally:
                    self.db.execute("ROLLBACK TO mismatch")
                    self.db.execute("RELEASE mismatch")

    def test_wrong_reason_rejected(self):
        self.db.execute("""
            UPDATE messages SET metadata = json_set(
                metadata,
                '$.duplicate_reception.reason',
                'other_reason'
            ) WHERE id = 200
        """)
        self.assertIsNone(
            verified_duplicate_reception(self.db, 200)
        )

    def test_unconfirmed_original_rejected(self):
        self.db.execute("""
            UPDATE public_publish_batches
            SET confirmed_at = NULL
        """)
        self.assertIsNone(
            verified_duplicate_reception(self.db, 200)
        )

    def test_public_original_accepted(self):
        self.assertTrue(
            duplicate_original_is_public(
                self.public, 100, {200}
            )
        )

    def test_missing_public_original_rejected(self):
        self.assertFalse(
            duplicate_original_is_public(
                self.public, 999, {200}
            )
        )

    def test_original_in_targets_rejected(self):
        self.assertFalse(
            duplicate_original_is_public(
                self.public, 100, {100, 200}
            )
        )

    def test_withdrawn_original_rejected(self):
        (self.public / "retractions.json").write_text(
            json.dumps({
                "schema_version": 1,
                "messages": {
                    "msg-100": {"reason": "withdrawn"}
                },
            })
        )

        self.assertFalse(
            duplicate_original_is_public(
                self.public, 100, {200}
            )
        )

    def test_invalid_registry_rejected(self):
        (self.public / "retractions.json").write_text(
            json.dumps({
                "schema_version": 99,
                "messages": {},
            })
        )

        with self.assertRaises(ValueError):
            duplicate_original_is_public(
                self.public, 100, {200}
            )


if __name__ == "__main__":
    unittest.main()
