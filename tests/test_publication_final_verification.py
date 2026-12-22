import json
import sqlite3
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from app.public_publish import PublicationQueue


class FinalPublicationVerificationTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.path = Path(self.temp.name) / "test.db"

        with self.connect() as con:
            con.executescript("""
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY,
                    decode_status TEXT,
                    protocol TEXT,
                    metadata TEXT,
                    decoder TEXT,
                    norad_id INTEGER,
                    payload_hex TEXT
                );

                CREATE TABLE public_publish_queue (
                    message_id INTEGER PRIMARY KEY,
                    message TEXT,
                    batch_id TEXT
                );

                CREATE TABLE public_publish_batches (
                    id TEXT PRIMARY KEY,
                    confirmed_at TEXT,
                    next_attempt INTEGER DEFAULT 0
                );
            """)

        self.queue = object.__new__(PublicationQueue)

        self.connection_patch = patch.object(
            PublicationQueue,
            "connect",
            lambda instance: self.connect(),
        )

        self.connection_patch.start()
        self.addCleanup(self.connection_patch.stop)

    def connect(self):
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        self.addCleanup(con.close)
        return con

    def add_message(
        self,
        mid,
        protocol="AX25",
        metadata=None,
        status="decoded",
        batch=None,
    ):
        with self.connect() as con:
            con.execute(
                "INSERT INTO messages (id, decode_status, protocol, metadata) VALUES (?, ?, ?, ?)",
                (
                    mid,
                    status,
                    protocol,
                    json.dumps(metadata or {}),
                ),
            )

            con.execute(
                "INSERT INTO public_publish_queue VALUES (?, ?, ?)",
                (mid, "{}", batch),
            )

    def queued_ids(self):
        with self.connect() as con:
            return [
                row[0] for row in con.execute(
                    "SELECT message_id FROM public_publish_queue "
                    "ORDER BY message_id"
                )
            ]

    def test_valid_message_accepted(self):
        self.add_message(1)
        self.assertIsNotNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [1])

    def test_quarantined_message_removed(self):
        self.add_message(1, metadata={
            "verification": {
                "publication_status": "technical_only"
            }
        })

        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_crc_failure_removed(self):
        self.add_message(1, metadata={"crc_valid": False})
        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_invalid_ax25_removed(self):
        self.add_message(1, metadata={
            "protocol_analysis": {"structure_valid": False}
        })

        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_u482c_removed(self):
        self.add_message(1, protocol="SATYAML.U482C")
        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_lilacsat_removed(self):
        self.add_message(1, protocol="SATYAML.LILACSAT-1")
        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def add_unverified_payload(self, protocol, metadata=None):
        self.add_message(
            1,
            protocol=protocol,
            metadata=metadata,
        )

        with self.connect() as con:
            con.execute(
                "UPDATE messages SET payload_hex=? WHERE id=1",
                ("0102030405060708",),
            )

    def prepare_unverified_queue(self):
        from app.message_verification import classify

        with self.connect() as con:
            row = dict(con.execute(
                "SELECT * FROM messages WHERE id=1"
            ).fetchone())

            row["metadata"] = json.loads(row["metadata"])

            verification = classify(row)

            queued = {
                "payload_hex": row["payload_hex"].upper(),
                "verification": verification,
                "observation": {
                    "label": "Frame Decoded",
                    "science_value": 0,
                    "quality": 0,
                },
            }

            con.execute(
                "UPDATE public_publish_queue SET message=? WHERE message_id=1",
                (json.dumps(queued),),
            )

    def test_missing_unverified_label_rejected(self):
        self.add_unverified_payload("SATYAML.U482C")
        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_stale_unverified_payload_rejected(self):
        self.add_unverified_payload("SATYAML.U482C")
        self.prepare_unverified_queue()

        with self.connect() as con:
            con.execute(
                "UPDATE messages SET payload_hex='FFFF' WHERE id=1"
            )

        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_unverified_telemetry_rejected(self):
        self.add_unverified_payload("SATYAML.U482C")
        self.prepare_unverified_queue()

        with self.connect() as con:
            queued = json.loads(con.execute(
                "SELECT message FROM public_publish_queue WHERE message_id=1"
            ).fetchone()[0])

            queued["telemetry"] = {"temperature": 25}

            con.execute(
                "UPDATE public_publish_queue SET message=? WHERE message_id=1",
                (json.dumps(queued),),
            )

        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_u482c_with_payload_accepted(self):
        self.add_unverified_payload("SATYAML.U482C")
        self.prepare_unverified_queue()
        self.assertIsNotNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [1])

    def test_lilacsat_with_payload_accepted(self):
        self.add_unverified_payload("SATYAML.LILACSAT-1")
        self.prepare_unverified_queue()
        self.assertIsNotNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [1])

    def test_raw_transport_with_payload_accepted(self):
        self.add_unverified_payload(
            "SATYAML.LILACSAT-1",
            {
                "transport_analysis": {
                    "status": "raw_transport_chunk"
                }
            },
        )
        self.prepare_unverified_queue()
        self.assertIsNotNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [1])

    def test_unverified_crc_failure_removed(self):
        self.add_unverified_payload(
            "SATYAML.U482C",
            {"crc_valid": False},
        )
        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_unverified_manual_quarantine_removed(self):
        self.add_unverified_payload(
            "SATYAML.U482C",
            {
                "verification": {
                    "publication_status": "technical_only",
                    "review_reason": "Manual historical review",
                }
            },
        )
        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_partial_message_removed(self):
        self.add_message(1, status="partial")
        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_mixed_queue(self):
        self.add_message(1)
        self.add_message(2, metadata={"crc_ok": False})
        self.add_message(3, protocol="SATYAML.U482C")
        self.add_message(4, protocol="LORA", metadata={
            "crc_valid": True
        })

        self.assertIsNotNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [1, 4])

    def test_original_message_preserved(self):
        self.add_message(1, metadata={"verified": False})

        self.queue.next_batch(100)

        with self.connect() as con:
            count = con.execute(
                "SELECT COUNT(*) FROM messages"
            ).fetchone()[0]

        self.assertEqual(count, 1)
        self.assertEqual(self.queued_ids(), [])

    def test_missing_original_message_removed(self):
        self.add_message(1)

        with self.connect() as con:
            con.execute("DELETE FROM messages WHERE id = 1")

        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_invalid_json_removed(self):
        self.add_message(1)

        with self.connect() as con:
            con.execute(
                "UPDATE messages SET metadata = ? WHERE id = 1",
                ("invalid-json",),
            )

        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [])

    def test_assigned_batch_preserved(self):
        self.add_message(
            1,
            metadata={"verified": False},
            batch="existing-batch",
        )

        with self.connect() as con:
            con.execute("""
                INSERT INTO public_publish_batches(id)
                VALUES ('existing-batch')
            """)

        batch = self.queue.next_batch(100)

        self.assertEqual(batch["id"], "existing-batch")
        self.assertEqual(self.queued_ids(), [1])

    def test_confirmed_publication_preserved(self):
        self.add_message(
            1,
            metadata={"verified": False},
            batch="confirmed-batch",
        )

        with self.connect() as con:
            con.execute("""
                INSERT INTO public_publish_batches(id, confirmed_at)
                VALUES ('confirmed-batch', '2026-12-20')
            """)

        self.assertIsNone(self.queue.next_batch(100))
        self.assertEqual(self.queued_ids(), [1])


if __name__ == "__main__":
    unittest.main()
