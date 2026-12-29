import json
import sqlite3
import unittest
from unittest.mock import patch

from app.live_iq import (
    SAFE_JOBS,
    LEGACY_PROTECTED_NORAD_IDS,
    PROTECTED_NORAD_IDS,
)

from app.science_priority import protected_science_norad_ids


class ScienceIQProtectionTests(unittest.TestCase):

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

        self.db.executescript("""
            CREATE TABLE capture_segments (
                id INTEGER PRIMARY KEY,
                started_at TEXT,
                ended_at TEXT,
                metadata TEXT
            );

            CREATE TABLE decode_jobs (
                capture_segment_id INTEGER,
                norad_id INTEGER,
                decoder_name TEXT,
                status TEXT,
                next_retry_at TEXT,
                last_error TEXT
            );
        """)

    def eligible(
        self,
        norad,
        hours=1,
        decoder="gr-satellites",
        status="partial",
        task_only=False,
        retry=None,
        error=None,
        continuous_lrpt=False,
    ):
        self.db.execute("DELETE FROM decode_jobs")
        self.db.execute("DELETE FROM capture_segments")

        metadata = {
            "tasks": [{"norad_id": norad}],
            "continuous_lrpt": continuous_lrpt,
        }

        self.db.execute("""
            INSERT INTO capture_segments (id, ended_at, metadata)
            VALUES (1, datetime('now', ?), ?)
        """, (f"-{hours} hours", json.dumps(metadata)))

        if not task_only:
            self.db.execute("""
                INSERT INTO decode_jobs
                VALUES (1, ?, ?, ?, ?, ?)
            """, (norad, decoder, status, retry, error))

        return bool(self.db.execute(
            "SELECT s.id FROM capture_segments s "
            "WHERE 1=1 " + SAFE_JOBS
        ).fetchone())

    def test_legacy_protection_preserved(self):
        self.assertTrue(
            LEGACY_PROTECTED_NORAD_IDS <= PROTECTED_NORAD_IDS
        )

    def test_new_science_satellites_protected(self):
        for norad in (
            39444, 59112, 61781, 61784, 67290,
            68446, 68796, 101094, 101095, 101098,
        ):
            with self.subTest(norad=norad):
                self.assertIn(norad, PROTECTED_NORAD_IDS)
                self.assertFalse(self.eligible(norad))

    def test_science_protected_without_decode_job(self):
        self.assertFalse(
            self.eligible(101098, task_only=True)
        )

    def test_science_protected_at_23_hours(self):
        self.assertFalse(self.eligible(39444, hours=23))

    def test_science_eligible_after_24_hours(self):
        self.assertTrue(self.eligible(39444, hours=25))

    def finalized_recovery_eligible(self, hours):
        self.eligible(39444)

        self.db.execute("""
            UPDATE capture_segments
            SET started_at=datetime('now', ?),
                ended_at=NULL,
                metadata=json_set(
                    metadata,
                    '$.recovery_state', 'finalized',
                    '$.iq_verified', 1
                )
            WHERE id=1
        """, (f"-{hours} hours",))

        return bool(self.db.execute(
            "SELECT s.id FROM capture_segments s "
            "WHERE 1=1 " + SAFE_JOBS
        ).fetchone())

    def test_finalized_science_recovery_protected_at_23_hours(self):
        self.assertFalse(self.finalized_recovery_eligible(23))

    def test_finalized_science_recovery_eligible_after_24_hours(self):
        self.assertTrue(self.finalized_recovery_eligible(25))

    def test_decoded_science_still_protected(self):
        self.assertFalse(
            self.eligible(67290, status="decoded")
        )

    def test_failed_science_still_protected(self):
        self.assertFalse(
            self.eligible(101095, status="failed")
        )

    def test_unsupported_science_still_protected(self):
        self.assertFalse(
            self.eligible(61781, status="unsupported")
        )

    def test_standard_telemetry_unchanged(self):
        self.assertTrue(self.eligible(99999))

    def test_orbcomm_unchanged(self):
        self.assertTrue(
            self.eligible(41182, decoder="orbcomm")
        )

    def test_pending_job_never_eligible(self):
        self.assertFalse(
            self.eligible(39444, hours=25, status="pending")
        )

    def test_processing_job_never_eligible(self):
        self.assertFalse(
            self.eligible(39444, hours=25, status="processing")
        )

    def test_retry_job_never_eligible(self):
        self.assertFalse(
            self.eligible(
                39444, hours=25, status="failed",
                retry="2099-01-01T00:00:00+00:00",
            )
        )

    def test_locked_job_never_eligible(self):
        self.assertFalse(
            self.eligible(
                39444, hours=25,
                error="database is locked",
            )
        )

    def test_meteor_continuous_capture_protected(self):
        self.assertFalse(
            self.eligible(99999, continuous_lrpt=True)
        )

    def test_science_label_protects_iq_even_when_channel_is_disabled(self):
        catalog = {
            "10001": {
                "channels": [{"score": 60}]
            },
            "10002": {
                "channels": [
                    {"score": 100, "enabled": False}
                ]
            },
            "10003": {
                "channels": [
                    {"score": 95, "status": "event_required"}
                ]
            },
            "10004": {
                "channels": [{"score": 30}]
            },
            "10005": {
                "enabled": False,
                "channels": [{"score": 100}]
            },
        }

        with patch(
            "app.science_priority.load_catalog",
            return_value=catalog,
        ), patch(
            "app.science_priority.load_vhf_trials",
            return_value={},
        ):
            self.assertEqual(
                protected_science_norad_ids(),
                frozenset({10001, 10002, 10003, 10004, 10005}),
            )


if __name__ == "__main__":
    unittest.main()
