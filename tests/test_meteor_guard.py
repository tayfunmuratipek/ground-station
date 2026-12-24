from datetime import datetime, timezone, timedelta
import sqlite3
import unittest
from unittest.mock import patch
from app import database


class MeteorGuard(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE listening_tasks(norad_id,status,center_frequency_hz,rise_at,set_at);
            CREATE TABLE capture_sessions(status,planned_start_at,planned_end_at,metadata);
            CREATE TABLE decode_jobs(id,status,decoder_name,attempt_count,next_retry_at,created_at, capture_segment_id INTEGER, norad_id INTEGER, decode_context TEXT DEFAULT '{}', frame_counts TEXT, last_error TEXT, completed_at TEXT, updated_at TEXT);
        """)
        mock = patch.object(database, 'get_connection', return_value=self.db)
        mock.start()
        self.addCleanup(mock.stop)
        self.start = datetime(2026,12,21,4,14,59,tzinfo=timezone.utc)
        self.end = self.start + timedelta(seconds=640)

    def test_guard_limits_and_scope(self):
        self.db.execute("INSERT INTO listening_tasks VALUES(59051,'pending',137100000,?,?)",
                        (self.start.isoformat(), self.end.isoformat()))
        self.assertFalse(database.meteor_capture_guard(self.start-timedelta(seconds=181)))
        self.assertTrue(database.meteor_capture_guard(self.start-timedelta(seconds=180)))
        self.assertFalse(database.meteor_capture_guard(self.end))
        self.db.execute("UPDATE listening_tasks SET center_frequency_hz=1700000000")
        self.assertFalse(database.meteor_capture_guard(self.start))

    def test_session_protected_even_after_assignment(self):
        self.db.execute("""INSERT INTO capture_sessions VALUES('capturing',?,?,
                           '{"continuous_lrpt":true}')""",
                        (self.start.isoformat(), self.end.isoformat()))
        self.assertTrue(database.meteor_capture_guard(self.start))
        self.assertFalse(database.meteor_capture_guard(self.end))

    def test_new_weather_before_due_weather_before_other_work(self):
        self.db.executescript("""
            INSERT INTO decode_jobs (id,status,decoder_name,attempt_count,next_retry_at,created_at) VALUES(1,'pending','orbcomm',0,NULL,1),
            (2,'failed','satdump',1,'2026-12-20',2),
            (3,'pending','satdump',0,NULL,3),
            (4,'failed','satdump',1,'2026-12-22',4);
        """)
        for prefer in (True,False):
            jobs=database.get_retryable_decode_jobs(self.start.isoformat(), prefer_telemetry=prefer)
            self.assertEqual([j['id'] for j in jobs],[3,2,1])

    def test_orbcomm_always_last(self):
        self.db.executescript("""
            INSERT INTO decode_jobs (id,status,decoder_name,attempt_count,next_retry_at,created_at) VALUES
            (1,'pending','orbcomm',0,NULL,1),
            (2,'pending','cw',0,NULL,2),
            (3,'pending','lora',0,NULL,3),
            (4,'pending','gr-satellites',0,NULL,4),
            (5,'pending','satdump',0,NULL,5),
            (6,'failed','orbcomm',1,'2026-12-20',6),
            (7,'failed','direwolf',1,'2026-12-20',7),
            (8,'failed','satdump',1,'2026-12-20',8);
        """)

        for prefer in (True, False):
            with self.subTest(prefer_telemetry=prefer):
                jobs = database.get_retryable_decode_jobs(
                    self.start.isoformat(),
                    prefer_telemetry=prefer,
                )
                self.assertEqual(
                    [j["id"] for j in jobs],
                    [5, 8, 2, 3, 4, 7, 1, 6],
                )

                first = database.get_retryable_decode_jobs(
                    self.start.isoformat(),
                    limit=1,
                    prefer_telemetry=prefer,
                )
                self.assertEqual(first[0]["id"], 5)

    def test_orbcomm_runs_when_alone(self):
        self.db.execute("""
            INSERT INTO decode_jobs (id,status,decoder_name,attempt_count,next_retry_at,created_at) VALUES
            (1,'pending','orbcomm',0,NULL,1)
        """)

        jobs = database.get_retryable_decode_jobs(
            self.start.isoformat(), limit=1
        )
        self.assertEqual([j["id"] for j in jobs], [1])
