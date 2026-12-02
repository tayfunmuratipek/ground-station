import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import database


class RadioFrequencyDatabaseTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = (
            Path(self.temp_dir.name) / "test_groundstation.db"
        )

        self.database_patch = patch.object(
            database,
            "DATABASE_PATH",
            self.database_path,
        )
        self.database_patch.start()

        with sqlite3.connect(self.database_path) as connection:
            connection.execute("""
                CREATE TABLE radio_frequencies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    norad_id INTEGER NOT NULL,
                    description TEXT,
                    low_hz REAL NOT NULL,
                    high_hz REAL NOT NULL,
                    source TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT '',
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(
                        norad_id,
                        low_hz,
                        high_hz,
                        source,
                        mode,
                        status
                    )
                )
            """)
            connection.execute("""
                CREATE TABLE listening_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_key TEXT NOT NULL UNIQUE,
                    norad_id INTEGER NOT NULL,
                    satellite_name TEXT NOT NULL,
                    rise_at TEXT NOT NULL,
                    set_at TEXT NOT NULL,
                    low_hz REAL NOT NULL,
                    high_hz REAL NOT NULL,
                    center_frequency_hz REAL NOT NULL,
                    max_elevation_deg REAL,
                    modes TEXT NOT NULL DEFAULT '[]',
                    mode_classification TEXT NOT NULL DEFAULT '{}',
                    sources TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (
                            status IN (
                                'pending',
                                'active',
                                'completed',
                                'failed',
                                'skipped'
                            )
                        ),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    started_at TEXT,
                    completed_at TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
        database.initialize_database()

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def test_migration_adds_transmitter_metadata_columns(self):
        with database.get_connection() as connection:
            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(radio_frequencies)"
                ).fetchall()
            }

        self.assertTrue({
            "modulation",
            "baudrate",
            "framing",
            "transmitter_name",
        }.issubset(columns))
        with database.get_connection() as connection:
            listening_task_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(listening_tasks)"
                ).fetchall()
            }

        self.assertIn("transmitters", listening_task_columns)

    def test_save_and_read_listening_task_transmitters(self):
        transmitters = [
            {
                "source": "gr_satellites",
                "modulation": "GMSK",
                "baudrate": 9600,
                "framing": "AX.25",
                "transmitter_name": "Telemetry",
            }
        ]

        task = {
            "norad_id": 12345,
            "satellite_name": "Test Satellite",
            "rise_at": "2030-01-01T10:00:00+00:00",
            "set_at": "2030-01-01T11:00:00+00:00",
            "low_hz": 145800000,
            "high_hz": 145800000,
            "center_frequency_hz": 145800000,
            "max_elevation_deg": 45.0,
            "modes": ["GMSK"],
            "mode_classification": {},
            "sources": ["gr_satellites"],
            "transmitters": transmitters,
        }

        result = database.save_listening_tasks(
            [task],
            database_path=self.database_path,
        )

        self.assertEqual(result["inserted"], 1)

        window_tasks = database.get_listening_tasks_in_window(
            "2030-01-01T10:15:00+00:00",
            "2030-01-01T10:45:00+00:00",
        )

        self.assertEqual(len(window_tasks), 1)
        self.assertEqual(
            window_tasks[0]["transmitters"],
            transmitters,
        )

        pending_tasks = database.get_pending_listening_tasks(
            now="2030-01-01T10:30:00+00:00",
        )

        self.assertEqual(len(pending_tasks), 1)
        self.assertEqual(
            pending_tasks[0]["transmitters"],
            transmitters,
        )

    def test_save_radio_frequency_with_transmitter_metadata(self):
        frequency_details = {
            12345: [
                {
                    "description": "Satellite telemetry",
                    "low_hz": 145800000,
                    "high_hz": 145800000,
                    "source": "gr_satellites",
                    "mode": "GMSK",
                    "status": "active",
                    "modulation": "GMSK",
                    "baudrate": 9600,
                    "framing": "AX.25",
                    "transmitter_name": "Telemetry",
                }
            ]
        }

        inserted = database.save_radio_frequencies(
            frequency_details
        )

        self.assertEqual(inserted, 1)

        with database.get_connection() as connection:
            row = connection.execute("""
                SELECT modulation, baudrate, framing, transmitter_name
                FROM radio_frequencies
                WHERE norad_id = ?
            """, (12345,)).fetchone()

        self.assertEqual(row["modulation"], "GMSK")
        self.assertEqual(row["baudrate"], 9600)
        self.assertEqual(row["framing"], "AX.25")
        self.assertEqual(row["transmitter_name"], "Telemetry")

    def test_duplicate_preserves_existing_metadata_when_new_values_are_empty(self):
        original = {
            12345: [
                {
                    "description": "Satellite telemetry",
                    "low_hz": 145800000,
                    "high_hz": 145800000,
                    "source": "gr_satellites",
                    "mode": "GMSK",
                    "status": "active",
                    "modulation": "GMSK",
                    "baudrate": 9600,
                    "framing": "AX.25",
                    "transmitter_name": "Telemetry",
                }
            ]
        }

        database.save_radio_frequencies(original)

        updated = {
            12345: [
                {
                    "description": "",
                    "low_hz": 145800000,
                    "high_hz": 145800000,
                    "source": "gr_satellites",
                    "mode": "GMSK",
                    "status": "active",
                    "modulation": None,
                    "baudrate": None,
                    "framing": None,
                    "transmitter_name": None,
                }
            ]
        }

        inserted = database.save_radio_frequencies(updated)

        self.assertEqual(inserted, 0)

        with database.get_connection() as connection:
            row = connection.execute("""
                SELECT description, modulation, baudrate, framing,
                       transmitter_name
                FROM radio_frequencies
                WHERE norad_id = ?
            """, (12345,)).fetchone()

        self.assertEqual(row["description"], "Satellite telemetry")
        self.assertEqual(row["modulation"], "GMSK")
        self.assertEqual(row["baudrate"], 9600)
        self.assertEqual(row["framing"], "AX.25")
        self.assertEqual(row["transmitter_name"], "Telemetry")

    def test_capture_session_preserves_transmitter_metadata(self):
        transmitters = [
            {
                "source": "gr_satellites",
                "modulation": "GMSK",
                "baudrate": 9600,
                "framing": "AX.25",
                "transmitter_name": "Telemetry",
            }
        ]

        session = {
            "start_at": "2030-01-01T10:00:00+00:00",
            "end_at": "2030-01-01T10:10:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 145800000,
            "high_hz": 145800000,
            "bandwidth_hz": 2000000,
            "task_count": 1,
            "satellite_count": 1,
            "score": 100,
            "tasks": [
                {
                    "norad_id": 12345,
                    "satellite_name": "Test Satellite",
                    "transmitters": transmitters,
                }
            ],
        }

        session_key = "test-capture-transmitter-metadata"

        created = database.create_capture_session(
            session,
            session_key,
        )

        self.assertTrue(created)

        stored = database.get_capture_session(session_key)

        self.assertIsNotNone(stored)
        self.assertEqual(
            stored["metadata"]["tasks"][0]["transmitters"],
            transmitters,
        )
        self.assertEqual(stored["metadata"]["score"], 100)

    def test_duplicate_updates_metadata_when_new_values_are_available(self):
        original = {
            12345: [
                {
                    "description": "Satellite telemetry",
                    "low_hz": 145800000,
                    "high_hz": 145800000,
                    "source": "gr_satellites",
                    "mode": "GMSK",
                    "status": "active",
                    "modulation": "GMSK",
                    "baudrate": 9600,
                    "framing": "AX.25",
                    "transmitter_name": "Telemetry",
                }
            ]
        }

        database.save_radio_frequencies(original)

        updated = {
            12345: [
                {
                    "description": "Updated telemetry",
                    "low_hz": 145800000,
                    "high_hz": 145800000,
                    "source": "gr_satellites",
                    "mode": "GMSK",
                    "status": "active",
                    "modulation": "BPSK",
                    "baudrate": 4800,
                    "framing": "CCSDS",
                    "transmitter_name": "Updated Beacon",
                }
            ]
        }

        inserted = database.save_radio_frequencies(updated)

        self.assertEqual(inserted, 0)

        with database.get_connection() as connection:
            row = connection.execute("""
                SELECT description, modulation, baudrate, framing,
                       transmitter_name
                FROM radio_frequencies
                WHERE norad_id = ?
            """, (12345,)).fetchone()

        self.assertEqual(row["description"], "Updated telemetry")
        self.assertEqual(row["modulation"], "BPSK")
        self.assertEqual(row["baudrate"], 4800)
        self.assertEqual(row["framing"], "CCSDS")
        self.assertEqual(row["transmitter_name"], "Updated Beacon")

    def test_save_message_with_capture_segment_id(self):
        session = {
            "start_at": "2030-01-01T10:00:00+00:00",
            "end_at": "2030-01-01T11:00:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 145000000,
            "high_hz": 146000000,
            "bandwidth_hz": 2000000,
            "task_count": 1,
            "satellite_count": 1,
            "tasks": [],
        }

        session_key = "test-message-segment-session"
        database.create_capture_session(session, session_key)

        segment_id = database.create_capture_segment(session_key)

        message_id = database.save_message({
            "captured_at": "2030-01-01T10:05:00+00:00",
            "norad_id": 25544,
            "satellite_name": "ISS",
            "capture_session_key": session_key,
            "capture_segment_id": segment_id,
        })

        with database.get_connection() as connection:
            row = connection.execute(
                "SELECT capture_segment_id FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()

        self.assertEqual(row["capture_segment_id"], segment_id)

    def test_save_message_without_capture_segment_id(self):
        message_id = database.save_message({
            "captured_at": "2030-01-01T10:05:00+00:00",
            "norad_id": 25544,
            "satellite_name": "ISS",
        })

        with database.get_connection() as connection:
            row = connection.execute(
                "SELECT capture_segment_id FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()

        self.assertIsNone(row["capture_segment_id"])

    def test_capture_session_can_expire(self):
        session = {
            "start_at": "2030-01-01T10:00:00+00:00",
            "end_at": "2030-01-01T10:10:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 145000000,
            "high_hz": 146000000,
            "bandwidth_hz": 2000000,
            "task_count": 1,
            "satellite_count": 1,
            "tasks": [],
        }

        session_key = "test-expired-session"

        database.create_capture_session(session, session_key)

        updated = database.update_capture_session_status(
            session_key,
            "expired",
        )

        self.assertTrue(updated)

        stored = database.get_capture_session(session_key)

        self.assertEqual(stored["status"], "expired")
        self.assertIsNotNone(stored["ended_at"])

    def test_expired_migration_preserves_sessions_and_segments(self):
        with database.get_connection() as connection:
            connection.execute("DROP TABLE capture_segments")
            connection.execute("DROP TABLE capture_sessions")

            connection.execute("""
                CREATE TABLE capture_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_key TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'planned'
                        CHECK (
                            status IN (
                                'planned', 'waiting', 'capturing',
                                'completed', 'failed', 'cancelled'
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

            connection.execute("""
                INSERT INTO capture_sessions (
                    session_key, status, planned_start_at, planned_end_at,
                    center_frequency_hz, low_hz, high_hz, bandwidth_hz,
                    task_count, satellite_count, metadata, attempts
                )
                VALUES (
                    'migration-test-session', 'planned',
                    '2030-01-01T10:00:00+00:00',
                    '2030-01-01T10:10:00+00:00',
                    145800000, 145000000, 146000000, 2000000,
                    1, 1, '{"preserved": true}', 2
                )
            """)

            connection.execute("""
                CREATE TABLE capture_segments_test (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    capture_session_key TEXT NOT NULL,
                    segment_index INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'planned',
                    FOREIGN KEY (capture_session_key)
                        REFERENCES capture_sessions_old(session_key)
                )
            """)

            connection.execute("""
                INSERT INTO capture_segments_test (
                    capture_session_key, segment_index
                )
                VALUES ('migration-test-session', 1)
            """)

            connection.execute("""
                DROP TABLE capture_segments_test
            """)

            connection.execute("""
                CREATE TABLE IF NOT EXISTS capture_segments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    capture_session_key TEXT NOT NULL,
                    segment_index INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'planned'
                        CHECK (
                            status IN (
                                'planned', 'recording', 'completed',
                                'failed', 'cancelled'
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
                    UNIQUE (capture_session_key, segment_index)
                )
            """)

            connection.execute("""
                INSERT INTO capture_segments (
                    capture_session_key, segment_index
                )
                VALUES ('migration-test-session', 1)
            """)

            database._migrate_capture_sessions_expired(connection)
            database._migrate_capture_sessions_expired(connection)

            session = connection.execute("""
                SELECT *
                FROM capture_sessions
                WHERE session_key = 'migration-test-session'
            """).fetchone()

            segment = connection.execute("""
                SELECT *
                FROM capture_segments
                WHERE capture_session_key = 'migration-test-session'
            """).fetchone()

            self.assertEqual(session["status"], "planned")
            self.assertEqual(session["attempts"], 2)
            self.assertEqual(session["metadata"], '{"preserved": true}')
            self.assertIsNotNone(segment)
            foreign_keys = connection.execute("""
                PRAGMA foreign_key_list(capture_segments)
            """).fetchall()

            self.assertEqual(len(foreign_keys), 1)
            self.assertEqual(
                foreign_keys[0]["table"],
                "capture_sessions",
            )
            self.assertEqual(
                foreign_keys[0]["from"],
                "capture_session_key",
            )
            self.assertEqual(
                foreign_keys[0]["to"],
                "session_key",
            )

            session_count = connection.execute("""
                SELECT COUNT(*)
                FROM capture_sessions
            """).fetchone()[0]

            segment_count = connection.execute("""
                SELECT COUNT(*)
                FROM capture_segments
            """).fetchone()[0]

            self.assertEqual(session_count, 1)
            self.assertEqual(segment_count, 1)

            table_sql = connection.execute("""
                SELECT sql
                FROM sqlite_master
                WHERE type = 'table'
                  AND name = 'capture_sessions'
            """).fetchone()["sql"]

            self.assertIn("'expired'", table_sql)

if __name__ == "__main__":
    unittest.main()
