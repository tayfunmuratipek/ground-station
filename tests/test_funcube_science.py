import json
import sqlite3
import subprocess
import unittest
from unittest.mock import patch

from app import funcube_recovery as recovery
from app.public_metadata import (
    public_analysis,
    merge_reception_metadata,
)


STREAM = bytes(i % 256 for i in range(2400))


def frame(chunk):
    return (
        bytes([128 + chunk])
        + bytes(55)
        + STREAM[chunk * 200:(chunk + 1) * 200]
    )


class FUNcubeRecoveryTests(unittest.TestCase):

    def setUp(self):
        self.db = sqlite3.connect(":memory:")

        self.db.execute("""
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY,
                norad_id INTEGER,
                capture_session_key TEXT,
                decode_status TEXT,
                payload_hex TEXT,
                captured_at TEXT,
                metadata TEXT
            )
        """)

    def tearDown(self):
        self.db.close()

    def insert(
        self,
        chunk,
        payload=None,
        session="test-session",
        norad=39444,
        status="decoded",
        **extra,
    ):
        metadata = {
            "verified": True,
            "application_telemetry": {
                "decoder": "funcube_1",
                "sequence_candidate": 0,
                "packet_type": f"WO{chunk + 1}",
            },
            **extra,
        }

        cursor = self.db.execute("""
            INSERT INTO messages (
                norad_id,
                capture_session_key,
                decode_status,
                payload_hex,
                captured_at,
                metadata
            )
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            norad,
            session,
            status,
            (payload if payload is not None
             else frame(chunk)).hex(),
            f"2026-12-21T05:00:{chunk:02d}+00:00",
            json.dumps(metadata),
        ))

        self.db.commit()
        return cursor.lastrowid

    def populate(self, missing=None):
        for chunk in range(12):
            if chunk != missing:
                self.insert(chunk)

    def persist(self):
        result = recovery.persist_recovery(
            self.db, "test-session", 0
        )
        self.db.commit()
        return result

    def assembly(self):
        row = self.db.execute("""
            SELECT json_extract(
                metadata, '$.funcube_whole_orbit'
            )
            FROM messages
            WHERE id = 1
        """).fetchone()

        return json.loads(row[0]) if row and row[0] else None

    def test_complete_recovery(self):
        self.populate()
        self.assertEqual(self.persist(), 1)

        result = self.assembly()

        self.assertTrue(result["complete"])
        self.assertEqual(result["record_count"], 104)
        self.assertEqual(
            result["recovered_cross_frame_records"], 11
        )
        self.assertFalse(result["science_payload_verified"])

        self.assertEqual(
            sorted(r["sample_index"] for r in result["records"]),
            list(range(104)),
        )

    def test_partial_recovery_upgrade(self):
        self.populate(missing=6)
        self.persist()

        self.assertFalse(self.assembly()["complete"])
        self.assertLess(self.assembly()["record_count"], 104)

        self.insert(6)
        self.persist()

        self.assertTrue(self.assembly()["complete"])
        self.assertEqual(self.assembly()["record_count"], 104)

    def test_duplicate_frame(self):
        self.populate()
        self.insert(5)
        self.persist()

        self.assertEqual(self.assembly()["record_count"], 104)

    def test_conflicting_frame(self):
        self.populate()
        self.persist()

        conflict = bytearray(frame(5))
        conflict[100] ^= 255

        self.insert(5, payload=bytes(conflict))

        self.assertIsNone(self.persist())
        self.assertIsNone(self.assembly())

    def test_original_payloads_preserved(self):
        self.populate()

        before = self.db.execute("""
            SELECT id, payload_hex FROM messages ORDER BY id
        """).fetchall()

        self.persist()

        after = self.db.execute("""
            SELECT id, payload_hex FROM messages ORDER BY id
        """).fetchall()

        self.assertEqual(before, after)

    def test_idempotent_recovery(self):
        self.populate()
        self.persist()

        changes = self.db.total_changes

        self.persist()

        self.assertEqual(self.db.total_changes, changes)

    def test_source_isolation(self):
        self.insert(0)

        self.insert(1, session="other-session")
        self.insert(2, norad=99999)
        self.insert(3, status="partial")
        self.insert(4, verified=False)
        self.insert(5, crc_ok=False)
        self.insert(6, crc_valid=False)

        rows = recovery.source_rows(
            self.db, "test-session", 0
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 1)

    def test_worker_failure_preserves_assembly(self):
        self.populate()
        self.persist()

        original = self.assembly()

        with patch(
            "app.funcube_recovery.subprocess.run",
            side_effect=subprocess.TimeoutExpired("worker", 20),
        ):
            with self.assertRaises(recovery.RecoveryWorkerError):
                self.persist()

        self.db.rollback()

        self.assertEqual(self.assembly(), original)

    def test_invalid_worker_response(self):
        self.populate()

        for response in ("invalid-json", "[]", "{}", "[null]"):
            with self.subTest(response=response):
                with patch(
                    "app.funcube_recovery.subprocess.run",
                    return_value=subprocess.CompletedProcess(
                        [], 0, stdout=response, stderr=""
                    ),
                ):
                    with self.assertRaises(
                        recovery.RecoveryWorkerError
                    ):
                        self.persist()

    def test_public_metadata_lifecycle(self):
        self.populate(missing=6)
        self.persist()

        app = {
            "decoder": "funcube_1",
            "packet_type": "WO1",
            "science_payload_verified": False,
        }

        def public():
            return public_analysis({
                "application_telemetry": app,
                "funcube_whole_orbit": self.assembly(),
            })

        partial = public()

        self.assertFalse(
            partial["funcube_whole_orbit"]["complete"]
        )

        self.insert(6)
        self.persist()

        complete = merge_reception_metadata(partial, public())

        self.assertEqual(
            complete["funcube_whole_orbit"]["record_count"],
            104,
        )

        invalidated = merge_reception_metadata(
            complete,
            public_analysis({"application_telemetry": app}),
        )

        self.assertNotIn("funcube_whole_orbit", invalidated)


if __name__ == "__main__":
    unittest.main()
