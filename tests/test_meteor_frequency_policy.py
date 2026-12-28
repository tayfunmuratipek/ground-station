import json
import sqlite3
import unittest

from app.database import (
    _meteor_frequency_policy,
    _METEOR_FALLBACK_READY,
)


class MeteorFrequencyPolicyTests(unittest.TestCase):

    NOW = "2026-12-24T15:00:00+00:00"

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

        self.db.execute("""
            CREATE TABLE decode_jobs (
                id INTEGER PRIMARY KEY,
                capture_segment_id INTEGER,
                norad_id INTEGER,
                decoder_name TEXT,
                status TEXT,
                decode_context TEXT,
                frame_counts TEXT,
                next_retry_at TEXT,
                last_error TEXT,
                completed_at TEXT,
                updated_at TEXT
            )
        """)

    def insert(self, job_id, frequency, status="pending",
               norad=59051, segment=1, counts=None,
               retry=None, decoder="satdump"):

        self.db.execute("""
            INSERT INTO decode_jobs VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL
            )
        """, (
            job_id, segment, norad, decoder, status,
            json.dumps({"context": {"frequency_hz": frequency}}),
            json.dumps(counts or {}),
            retry,
        ))

    def apply(self):
        _meteor_frequency_policy(self.db, self.NOW)

    def status(self, job_id):
        return self.db.execute(
            "SELECT status FROM decode_jobs WHERE id=?",
            (job_id,),
        ).fetchone()[0]

    def ready(self):
        return {
            row[0] for row in self.db.execute(
                "SELECT id FROM decode_jobs WHERE status='pending'"
                + _METEOR_FALLBACK_READY
            )
        }

    def check_policy(self, status, expected, counts=None,
                     retry=None, norad=59051):

        self.insert(1, 137900000, status,
                    norad=norad, counts=counts, retry=retry)
        self.insert(2, 137100000, norad=norad)
        self.insert(3, 137912500, norad=norad)

        self.apply()

        actual = (
            "skipped" if self.status(2) == "unsupported"
            else "ready" if 2 in self.ready()
            else "waiting"
        )

        self.assertEqual(actual, expected)

        self.assertEqual(
            self.status(3),
            "unsupported" if norad in (57166, 59051) else "pending",
        )

    def test_primary_pending(self):
        self.check_policy("pending", "waiting")

    def test_primary_processing(self):
        self.check_policy("processing", "waiting")

    def test_primary_decoded(self):
        self.check_policy("decoded", "skipped")

    def test_valid_cadu_without_image(self):
        self.check_policy("partial", "skipped",
                          {"cadu_valid": 1})

    def test_merged_cadu_without_image(self):
        self.check_policy("partial", "skipped",
                          {"cadu_merged": 15})

    def test_raw_unvalidated_cadu(self):
        self.check_policy("partial", "ready",
                          {"cadu_standard": 100})

    def test_no_cadu(self):
        self.check_policy("partial", "ready")

    def test_technical_retry_pending(self):
        self.check_policy(
            "failed", "waiting",
            retry="2026-12-24T15:05:00+00:00",
        )

    def test_technical_retries_exhausted(self):
        self.check_policy("failed", "ready")

    def test_meteor_m2_3_decoded(self):
        self.check_policy("decoded", "skipped", norad=57166)

    def test_fallback_only_recording(self):
        self.insert(2, 137100000)
        self.apply()
        self.assertIn(2, self.ready())

    def test_independent_segments(self):
        self.insert(1, 137900000, "decoded", segment=99)
        self.insert(2, 137100000)
        self.apply()
        self.assertIn(2, self.ready())

    def test_other_decoders_unaffected(self):
        self.insert(1, 137900000, "processing")
        self.insert(2, 137100000)
        self.insert(3, 435265000, norad=12345, decoder="cw")
        self.apply()
        self.assertNotIn(2, self.ready())
        self.assertIn(3, self.ready())

    def test_existing_processing_job_not_modified(self):
        self.insert(1, 137912500, "processing")
        self.apply()
        self.assertEqual(self.status(1), "processing")

    def test_policy_idempotent(self):
        self.insert(1, 137900000, "decoded")
        self.insert(2, 137100000)
        self.apply()
        first = self.db.execute(
            "SELECT * FROM decode_jobs ORDER BY id"
        ).fetchall()
        self.apply()
        second = self.db.execute(
            "SELECT * FROM decode_jobs ORDER BY id"
        ).fetchall()
        self.assertEqual(first, second)

    def test_idle_poll_does_not_request_writer_lock(self):
        self.insert(1, 137900000, "processing")
        self.insert(2, 137100000)
        self.db.commit()
        statements = []
        self.db.set_trace_callback(statements.append)
        self.apply()
        self.assertFalse(any("UPDATE decode_jobs" in sql for sql in statements))


class MeteorM23FrequencyPolicyTests(MeteorFrequencyPolicyTests):

    def insert(self, job_id, frequency, status="pending",
               norad=57166, **kwargs):
        return super().insert(
            job_id, frequency, status,
            norad=norad, **kwargs
        )

    def check_policy(self, status, expected, counts=None,
                     retry=None, norad=57166):
        return super().check_policy(
            status, expected, counts=counts,
            retry=retry, norad=norad
        )


class MeteorCrossSatelliteTests(MeteorFrequencyPolicyTests):

    def test_other_satellite_does_not_skip_fallback(self):
        self.insert(1, 137900000, "decoded", norad=59051)
        self.insert(2, 137100000, norad=57166)
        self.apply()
        self.assertIn(2, self.ready())

    def test_other_satellite_does_not_block_fallback(self):
        self.insert(1, 137900000, "processing", norad=57166)
        self.insert(2, 137100000, norad=59051)
        self.apply()
        self.assertIn(2, self.ready())

    def test_independent_primary_results(self):
        self.insert(1, 137900000, "decoded", norad=57166)
        self.insert(2, 137100000, norad=57166)
        self.insert(3, 137900000, "partial", norad=59051)
        self.insert(4, 137100000, norad=59051)

        self.apply()

        self.assertEqual(self.status(2), "unsupported")
        self.assertIn(4, self.ready())


if __name__ == "__main__":
    unittest.main()
