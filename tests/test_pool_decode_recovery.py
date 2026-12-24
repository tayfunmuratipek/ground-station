import sqlite3
import unittest

from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from app import database


class PoolDecodeRecoveryTests(unittest.TestCase):

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

        self.conn.execute("""
            CREATE TABLE decode_jobs (
                id INTEGER PRIMARY KEY,
                status TEXT NOT NULL,
                attempt_count INTEGER NOT NULL,
                last_error TEXT,
                next_retry_at TEXT,
                completed_at TEXT,
                updated_at TEXT,
                frame_counts TEXT
            )
        """)

        self.now = datetime(
            2026, 12, 24, 15, 0,
            tzinfo=timezone.utc,
        )

        @contextmanager
        def connection():
            with self.conn:
                yield self.conn

        p = patch.object(
            database,
            "get_connection",
            connection,
        )
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.conn.close)

    def add_job(self, job_id, status, attempts):
        with self.conn:
            self.conn.execute("""
                INSERT INTO decode_jobs
                    (id, status, attempt_count, frame_counts)
                VALUES (?, ?, ?, ?)
            """, (
                job_id,
                status,
                attempts,
                '{"cadu_valid": 12}',
            ))

    def row(self, job_id):
        return dict(self.conn.execute(
            "SELECT * FROM decode_jobs WHERE id=?",
            (job_id,),
        ).fetchone())

    def recover(self, ids):
        return database.recover_pool_decode_jobs(
            ids, now=self.now
        )

    def test_first_attempt_retry(self):
        self.add_job(1, "processing", 1)
        self.assertEqual(self.recover([1]), 1)

        row = self.row(1)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["attempt_count"], 1)
        self.assertEqual(
            row["next_retry_at"],
            (self.now + timedelta(seconds=60)).isoformat(),
        )
        self.assertIn("pool failure", row["last_error"])

    def test_second_attempt_retry(self):
        self.add_job(1, "processing", 2)
        self.assertEqual(self.recover([1]), 1)

        self.assertEqual(
            self.row(1)["next_retry_at"],
            (self.now + timedelta(seconds=300)).isoformat(),
        )

    def test_exhausted_attempts(self):
        self.add_job(1, "processing", 3)
        self.assertEqual(self.recover([1]), 1)

        self.assertEqual(self.row(1)["status"], "failed")
        self.assertIsNone(self.row(1)["next_retry_at"])
        self.assertEqual(self.row(1)["attempt_count"], 3)

    def test_unrelated_processing_job_preserved(self):
        self.add_job(1, "processing", 1)
        self.add_job(2, "processing", 1)

        before = self.row(2)
        self.assertEqual(self.recover([1]), 1)
        self.assertEqual(self.row(2), before)

    def test_nonprocessing_statuses_preserved(self):
        statuses = [
            "pending",
            "decoded",
            "partial",
            "unsupported",
            "failed",
        ]

        for i, status in enumerate(statuses, 1):
            self.add_job(i, status, 1)

        before = [self.row(i) for i in range(1, 6)]

        self.assertEqual(self.recover(range(1, 6)), 0)

        self.assertEqual(
            [self.row(i) for i in range(1, 6)],
            before,
        )

    def test_empty_selection_does_not_recover_everything(self):
        self.add_job(1, "processing", 1)
        before = self.row(1)

        self.assertEqual(self.recover([]), 0)
        self.assertEqual(self.row(1), before)

    def test_idempotent_recovery(self):
        self.add_job(1, "processing", 1)

        self.assertEqual(self.recover([1, 1]), 1)
        before = self.row(1)

        self.assertEqual(self.recover([1]), 0)
        self.assertEqual(self.row(1), before)

    def test_existing_frame_counts_preserved(self):
        self.add_job(1, "processing", 1)

        before = self.row(1)["frame_counts"]
        self.recover([1])

        self.assertEqual(
            self.row(1)["frame_counts"],
            before,
        )

    def test_multiple_affected_jobs(self):
        self.add_job(1, "processing", 1)
        self.add_job(2, "processing", 2)
        self.add_job(3, "processing", 3)
        self.add_job(4, "processing", 1)

        self.assertEqual(self.recover([1, 2, 3]), 3)

        for i in (1, 2, 3):
            self.assertEqual(self.row(i)["status"], "failed")

        self.assertEqual(self.row(4)["status"], "processing")


if __name__ == "__main__":
    unittest.main()
