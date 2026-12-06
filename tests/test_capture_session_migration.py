import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.database import _migrate_capture_sessions_expired


class CaptureSessionMigrationTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = (
            Path(self.temp_dir.name) / "migration_test.db"
        )

        self.connection = sqlite3.connect(self.database_path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")

        self.connection.execute("""
            CREATE TABLE capture_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_key TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'planned'
                    CHECK (
                        status IN (
                            'planned',
                            'waiting',
                            'capturing',
                            'completed',
                            'failed',
                            'cancelled'
                        )
                    ),
                started_at TEXT,
                ended_at TEXT,
                planned_start_at TEXT NOT NULL,
                planned_end_at TEXT NOT NULL,
                center_frequency_hz REAL NOT NULL,
                low_hz REAL NOT NULL,
                high_hz REAL NOT NULL,
                bandwidth_hz INTEGER NOT NULL,
                sample_rate_hz INTEGER,
                device_name TEXT,
                gain_db REAL,
                iq_file_path TEXT,
                file_size_bytes INTEGER,
                task_count INTEGER NOT NULL DEFAULT 0,
                satellite_count INTEGER NOT NULL DEFAULT 0,
                error_message TEXT,
                metadata TEXT NOT NULL DEFAULT '{}',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                next_retry_at TEXT,
                CHECK (planned_end_at > planned_start_at),
                CHECK (high_hz >= low_hz),
                CHECK (bandwidth_hz > 0)
            )
        """)

        self.connection.execute("""
            CREATE TABLE capture_segments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                capture_session_key TEXT NOT NULL,
                segment_index INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'planned'
                    CHECK (
                        status IN (
                            'planned',
                            'recording',
                            'completed',
                            'failed',
                            'cancelled'
                        )
                    ),
                started_at TEXT,
                ended_at TEXT,
                sample_rate_hz INTEGER,
                center_frequency_hz REAL,
                device_name TEXT,
                gain_db REAL,
                iq_file_path TEXT,
                file_size_bytes INTEGER,
                error_message TEXT,
                metadata TEXT NOT NULL DEFAULT '{}',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (capture_session_key)
                    REFERENCES capture_sessions(session_key)
                    ON DELETE CASCADE,
                UNIQUE (capture_session_key, segment_index),
                CHECK (
                    ended_at IS NULL
                    OR started_at IS NULL
                    OR ended_at >= started_at
                )
            )
        """)

        self.connection.execute("""
            INSERT INTO capture_sessions (
                id,
                session_key,
                status,
                planned_start_at,
                planned_end_at,
                center_frequency_hz,
                low_hz,
                high_hz,
                bandwidth_hz,
                task_count,
                satellite_count,
                metadata
            )
            VALUES (
                7,
                'migration-session',
                'capturing',
                '2030-01-01T10:00:00+00:00',
                '2030-01-01T11:00:00+00:00',
                145800000,
                145000000,
                146000000,
                2000000,
                2,
                1,
                '{"migration_test": true}'
            )
        """)

        self.connection.execute("""
            INSERT INTO capture_segments (
                id,
                capture_session_key,
                segment_index,
                status,
                sample_rate_hz,
                center_frequency_hz,
                metadata
            )
            VALUES
                (
                    41,
                    'migration-session',
                    1,
                    'completed',
                    2048000,
                    145800000,
                    '{"segment": 1}'
                ),
                (
                    42,
                    'migration-session',
                    2,
                    'planned',
                    2048000,
                    145800000,
                    '{"segment": 2}'
                )
        """)

        self.connection.commit()

    def tearDown(self):
        self.connection.close()
        self.temp_dir.cleanup()

    def test_migration_preserves_session_and_all_segments(self):
        _migrate_capture_sessions_expired(self.connection)

        session = self.connection.execute("""
            SELECT *
            FROM capture_sessions
            WHERE session_key = 'migration-session'
        """).fetchone()

        segments = self.connection.execute("""
            SELECT id, capture_session_key, segment_index,
                   status, sample_rate_hz, center_frequency_hz,
                   metadata
            FROM capture_segments
            WHERE capture_session_key = 'migration-session'
            ORDER BY segment_index
        """).fetchall()

        self.assertIsNotNone(session)
        self.assertEqual(session["id"], 7)
        self.assertEqual(session["status"], "capturing")
        self.assertEqual(session["metadata"], '{"migration_test": true}')

        self.assertEqual(len(segments), 2)
        self.assertEqual([row["id"] for row in segments], [41, 42])
        self.assertEqual(
            [row["segment_index"] for row in segments],
            [1, 2],
        )
        self.assertEqual(
            [row["status"] for row in segments],
            ["completed", "planned"],
        )
        self.assertEqual(
            [row["metadata"] for row in segments],
            ['{"segment": 1}', '{"segment": 2}'],
        )

        foreign_key_errors = self.connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        self.assertEqual(foreign_key_errors, [])

        table_sql = self.connection.execute("""
            SELECT sql
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'capture_sessions'
        """).fetchone()["sql"]

        self.assertIn("'expired'", table_sql)

    def test_migration_is_safe_to_run_again(self):
        _migrate_capture_sessions_expired(self.connection)
        _migrate_capture_sessions_expired(self.connection)

        segment_count = self.connection.execute("""
            SELECT COUNT(*)
            FROM capture_segments
            WHERE capture_session_key = 'migration-session'
        """).fetchone()[0]

        self.assertEqual(segment_count, 2)

    def test_migration_preserves_decode_jobs(self):
        self.connection.execute("""
            CREATE TABLE decode_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                capture_segment_id INTEGER NOT NULL,
                capture_session_key TEXT NOT NULL,
                norad_id INTEGER NOT NULL,
                decoder_name TEXT NOT NULL,
                decoder_version TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                next_retry_at TEXT,
                started_at TEXT,
                completed_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (capture_segment_id)
                    REFERENCES capture_segments(id)
                    ON DELETE CASCADE,
                FOREIGN KEY (capture_session_key)
                    REFERENCES capture_sessions(session_key)
                    ON DELETE CASCADE,
                UNIQUE (
                    capture_segment_id,
                    norad_id,
                    decoder_name,
                    decoder_version
                )
            )
        """)

        self.connection.execute("""
            INSERT INTO decode_jobs (
                id,
                capture_segment_id,
                capture_session_key,
                norad_id,
                decoder_name,
                decoder_version,
                status,
                attempt_count,
                last_error,
                next_retry_at,
                started_at
            )
            VALUES (
                91,
                41,
                'migration-session',
                12345,
                'test-decoder',
                '1.2',
                'failed',
                2,
                'Temporary decoder error',
                '2030-01-01T12:00:00+00:00',
                '2030-01-01T10:05:00+00:00'
            )
        """)

        self.connection.commit()

        _migrate_capture_sessions_expired(self.connection)

        job = self.connection.execute("""
            SELECT *
            FROM decode_jobs
            WHERE id = 91
        """).fetchone()

        self.assertIsNotNone(job)
        self.assertEqual(job["capture_segment_id"], 41)
        self.assertEqual(
            job["capture_session_key"],
            "migration-session",
        )
        self.assertEqual(job["norad_id"], 12345)
        self.assertEqual(job["decoder_name"], "test-decoder")
        self.assertEqual(job["decoder_version"], "1.2")
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 2)
        self.assertEqual(
            job["last_error"],
            "Temporary decoder error",
        )
        self.assertEqual(
            job["next_retry_at"],
            "2030-01-01T12:00:00+00:00",
        )

        foreign_key_errors = self.connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        self.assertEqual(foreign_key_errors, [])

if __name__ == "__main__":
    unittest.main()
