import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
from app import database
from datetime import datetime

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

        with closing(sqlite3.connect(self.database_path)) as connection:
            with connection:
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
        with closing(sqlite3.connect(self.database_path)) as connection:
            with connection:
                connection.execute("""
                    INSERT INTO radio_frequencies (
                        norad_id,
                        description,
                        low_hz,
                        high_hz,
                        source,
                        mode,
                        status
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    99999,
                    "Legacy frequency",
                    145800000,
                    145900000,
                    "legacy_test",
                    "FM",
                    "active",
                ))
        database.initialize_database()

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def test_foreign_keys_are_enabled_on_every_connection(self):
        with database.get_connection() as connection:
            result = connection.execute(
                "PRAGMA foreign_keys"
            ).fetchone()[0]

        self.assertEqual(result, 1)

    def test_capture_segment_foreign_key_and_cascade_delete(self):
        session_key = "foreign-key-cascade-test"
        self._create_session_for_status_test(session_key)

        segment_id = database.create_capture_segment(
            session_key,
            segment_index=1,
        )

        with database.get_connection() as connection:
            segment = connection.execute(
                """
                SELECT id
                FROM capture_segments
                WHERE id = ?
                """,
                (segment_id,),
            ).fetchone()

        self.assertIsNotNone(segment)

        with database.get_connection() as connection:
            connection.execute(
                "DELETE FROM capture_sessions WHERE session_key = ?",
                (session_key,),
            )

        with database.get_connection() as connection:
            remaining = connection.execute(
                """
                SELECT id
                FROM capture_segments
                WHERE id = ?
                """,
                (segment_id,),
            ).fetchone()

        self.assertIsNone(remaining)

        with self.assertRaises(sqlite3.IntegrityError):
            with database.get_connection() as connection:
                connection.execute(
                    """
                    INSERT INTO capture_segments (
                        capture_session_key,
                        segment_index
                    )
                    VALUES (?, ?)
                    """,
                    ("nonexistent-session", 1),
                )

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
            "frequency_type",
        }.issubset(columns))
        with database.get_connection() as connection:
            listening_task_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(listening_tasks)"
                ).fetchall()
            }

        self.assertIn("transmitters", listening_task_columns)

    def test_frequency_type_migration_defaults_existing_rows_to_range(self):
        with database.get_connection() as connection:
            row = connection.execute("""
                SELECT frequency_type
                FROM radio_frequencies
                WHERE norad_id = ?
            """, (99999,)).fetchone()

        self.assertIsNotNone(row)
        self.assertEqual(row["frequency_type"], "range")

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

        # A repeat schedule must not dirty an unchanged row.
        with database.get_connection(self.database_path) as connection:
            connection.execute(
                "UPDATE listening_tasks SET updated_at = '2000-01-01 00:00:00'"
            )
        database.save_listening_tasks([task], database_path=self.database_path)
        with database.get_connection(self.database_path) as connection:
            timestamp = connection.execute(
                "SELECT updated_at FROM listening_tasks"
            ).fetchone()["updated_at"]
        self.assertEqual(timestamp, "2000-01-01 00:00:00")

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
                    "frequency_type": "exact",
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
                SELECT modulation, baudrate, framing,
                       transmitter_name, frequency_type
                FROM radio_frequencies
                WHERE norad_id = ?
            """, (12345,)).fetchone()

        self.assertEqual(row["modulation"], "GMSK")
        self.assertEqual(row["baudrate"], 9600)
        self.assertEqual(row["framing"], "AX.25")
        self.assertEqual(row["transmitter_name"], "Telemetry")
        self.assertEqual(row["frequency_type"], "exact")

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

    def _make_duplicate_test_session(self, task_key):
        return {
            "start_at": "2099-01-01T10:00:00+00:00",
            "end_at": "2099-01-01T10:10:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 145000000,
            "high_hz": 146000000,
            "bandwidth_hz": 2000000,
            "task_count": 1,
            "satellite_count": 1,
            "tasks": [{"task_key": task_key}],
        }

    def test_capture_session_rejects_reserved_task(self):
        session = self._make_duplicate_test_session(
            "shared-task"
        )

        self.assertTrue(
            database.create_capture_session(
                session, "first-session"
            )
        )

        original = database.get_capture_session(
            "first-session"
        )

        self.assertFalse(
            database.create_capture_session(
                session, "duplicate-session"
            )
        )

        self.assertIsNone(
            database.get_capture_session(
                "duplicate-session"
            )
        )

        self.assertEqual(
            database.get_capture_session("first-session"),
            original,
        )

    def test_capture_session_allows_distinct_tasks(self):
        first = self._make_duplicate_test_session("task-a")
        second = self._make_duplicate_test_session("task-b")

        self.assertTrue(
            database.create_capture_session(
                first, "session-a"
            )
        )

        self.assertTrue(
            database.create_capture_session(
                second, "session-b"
            )
        )

    def test_capture_session_same_key_is_idempotent(self):
        session = self._make_duplicate_test_session(
            "shared-task"
        )

        self.assertTrue(
            database.create_capture_session(
                session, "same-session"
            )
        )

        original = database.get_capture_session(
            "same-session"
        )

        self.assertFalse(
            database.create_capture_session(
                session, "same-session"
            )
        )

        self.assertEqual(
            database.get_capture_session("same-session"),
            original,
        )

    def test_capture_session_concurrent_task_reservation(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        barrier = Barrier(2, timeout=10)

        def create(session_key):
            session = self._make_duplicate_test_session(
                "concurrent-task"
            )

            barrier.wait()

            return database.create_capture_session(
                session, session_key
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(create, "concurrent-a")
            second = executor.submit(create, "concurrent-b")

            results = [
                first.result(timeout=20),
                second.result(timeout=20),
            ]

        self.assertEqual(sorted(results), [False, True])

        with database.get_connection() as connection:
            count = connection.execute("""
                SELECT COUNT(*)
                FROM capture_sessions
                WHERE session_key IN (?, ?)
            """, (
                "concurrent-a",
                "concurrent-b",
            )).fetchone()[0]

        self.assertEqual(count, 1)

    def test_capture_session_respects_retry_reservation(self):
        cases = (
            ("valid_retry", 1, "2099-01-01T10:05:00+00:00", False),
            ("exhausted_retry", 3, "2099-01-01T10:05:00+00:00", False),
            ("no_retry", 1, None, False),
            ("retry_at_end", 1, "2099-01-01T10:10:00+00:00", False),
            ("retry_after_end", 1, "2099-01-01T10:11:00+00:00", False),
            ("never_attempted", 0, None, True),
        )

        for name, attempts, retry_at, expected in cases:
            with self.subTest(case=name):
                session = self._make_duplicate_test_session(
                    f"task-{name}"
                )

                original_key = f"original-{name}"
                candidate_key = f"candidate-{name}"

                self.assertTrue(
                    database.create_capture_session(
                        session,
                        original_key,
                    )
                )

                with database.get_connection() as connection:
                    connection.execute("""
                        UPDATE capture_sessions
                        SET status = 'failed',
                            attempts = ?,
                            max_attempts = 3,
                            next_retry_at = ?
                        WHERE session_key = ?
                    """, (
                        attempts,
                        retry_at,
                        original_key,
                    ))

                original = database.get_capture_session(
                    original_key
                )

                created = database.create_capture_session(
                    session,
                    candidate_key,
                )

                self.assertEqual(created, expected)

                candidate = database.get_capture_session(
                    candidate_key
                )

                if expected:
                    self.assertIsNotNone(candidate)
                else:
                    self.assertIsNone(candidate)

                self.assertEqual(
                    database.get_capture_session(original_key),
                    original,
                )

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

    def _create_session_for_status_test(self, session_key):
        session = {
            "start_at": "2030-01-01T10:00:00+00:00",
            "end_at": "2030-01-01T10:10:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 145800000,
            "high_hz": 145800000,
            "bandwidth_hz": 2000000,
        }
        database.create_capture_session(session, session_key)

    def test_expire_planned_capture_session(self):
        key = "bulk-expire-planned"
        self._create_session_for_status_test(key)

        segment_id = database.create_capture_segment(key)

        result = database.expire_capture_sessions(
            now="2030-01-01T10:11:00+00:00",
        )

        self.assertEqual(result["sessions_expired"], 1)
        self.assertEqual(result["segments_cancelled"], 1)

        session = database.get_capture_session(key)
        segment = database.get_capture_segment(segment_id)

        self.assertEqual(session["status"], "expired")
        self.assertIsNotNone(session["ended_at"])
        self.assertIsNone(session["next_retry_at"])

        self.assertEqual(segment["status"], "cancelled")
        self.assertIsNotNone(segment["ended_at"])

    def test_expire_waiting_capture_session_at_boundary(self):
        key = "bulk-expire-waiting"
        self._create_session_for_status_test(key)

        database.update_capture_session_status(
            key,
            "waiting",
        )

        segment_id = database.create_capture_segment(key)

        result = database.expire_capture_sessions(
            now="2030-01-01T10:10:00+00:00",
        )

        self.assertEqual(result["sessions_expired"], 1)
        self.assertEqual(result["segments_cancelled"], 1)

        self.assertEqual(
            database.get_capture_session(key)["status"],
            "expired",
        )

        self.assertEqual(
            database.get_capture_segment(segment_id)["status"],
            "cancelled",
        )

    def test_expire_preserves_future_capture_session(self):
        key = "bulk-expire-future"
        self._create_session_for_status_test(key)

        segment_id = database.create_capture_segment(key)

        result = database.expire_capture_sessions(
            now="2030-01-01T09:59:00+00:00",
        )

        self.assertEqual(result["sessions_expired"], 0)
        self.assertEqual(result["segments_cancelled"], 0)

        self.assertEqual(
            database.get_capture_session(key)["status"],
            "planned",
        )

        self.assertEqual(
            database.get_capture_segment(segment_id)["status"],
            "planned",
        )

    def test_expire_preserves_capturing_session(self):
        key = "bulk-expire-capturing"
        self._create_session_for_status_test(key)

        database.update_capture_session_status(
            key,
            "capturing",
        )

        segment_id = database.create_capture_segment(key)

        result = database.expire_capture_sessions(
            now="2030-01-01T10:11:00+00:00",
        )

        self.assertEqual(result["sessions_expired"], 0)
        self.assertEqual(result["segments_cancelled"], 0)

        self.assertEqual(
            database.get_capture_session(key)["status"],
            "capturing",
        )

        self.assertEqual(
            database.get_capture_segment(segment_id)["status"],
            "planned",
        )

    def test_expire_capture_sessions_is_idempotent(self):
        key = "bulk-expire-idempotent"
        self._create_session_for_status_test(key)

        segment_id = database.create_capture_segment(key)

        first = database.expire_capture_sessions(
            now="2030-01-01T10:11:00+00:00",
        )

        original_session = database.get_capture_session(key)
        original_segment = database.get_capture_segment(segment_id)

        second = database.expire_capture_sessions(
            now="2030-01-01T10:12:00+00:00",
        )

        self.assertEqual(first["sessions_expired"], 1)
        self.assertEqual(first["segments_cancelled"], 1)

        self.assertEqual(second["sessions_expired"], 0)
        self.assertEqual(second["segments_cancelled"], 0)

        self.assertEqual(
            database.get_capture_session(key),
            original_session,
        )

        self.assertEqual(
            database.get_capture_segment(segment_id),
            original_segment,
        )

    def test_expire_capture_sessions_rolls_back_on_error(self):
        key = "bulk-expire-rollback"
        self._create_session_for_status_test(key)

        segment_id = database.create_capture_segment(key)

        with database.get_connection() as connection:
            connection.execute("""
                CREATE TRIGGER reject_session_expiration
                BEFORE UPDATE OF status ON capture_sessions
                WHEN NEW.status = 'expired'
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'Simulated expiration failure'
                    );
                END
            """)

        with self.assertRaises(sqlite3.IntegrityError):
            database.expire_capture_sessions(
                now="2030-01-01T10:11:00+00:00",
            )

        self.assertEqual(
            database.get_capture_session(key)["status"],
            "planned",
        )

        self.assertEqual(
            database.get_capture_segment(segment_id)["status"],
            "planned",
        )

    def test_expire_preserves_completed_capture_segment(self):
        key = "bulk-expire-completed-segment"
        self._create_session_for_status_test(key)

        completed_id = database.create_capture_segment(key)

        database.update_capture_segment_status(
            completed_id,
            "recording",
        )

        database.update_capture_segment_status(
            completed_id,
            "completed",
            iq_file_path="/tmp/expiration-test.iq",
            file_size_bytes=4096,
        )

        original_segment = database.get_capture_segment(
            completed_id
        )

        self.assertEqual(
            original_segment["status"],
            "completed",
        )

        result = database.expire_capture_sessions(
            now="2030-01-01T10:11:00+00:00",
        )

        self.assertEqual(result["sessions_expired"], 1)
        self.assertEqual(result["segments_cancelled"], 0)

        self.assertEqual(
            database.get_capture_session(key)["status"],
            "expired",
        )

        self.assertEqual(
            database.get_capture_segment(completed_id),
            original_segment,
        )

    def test_planned_capture_session_can_expire(self):
        session_key = "test-planned-expired"
        self._create_session_for_status_test(session_key)

        updated = database.update_capture_session_status(
            session_key,
            "expired",
        )

        self.assertTrue(updated)

        stored = database.get_capture_session(session_key)
        self.assertEqual(stored["status"], "expired")
        self.assertIsNotNone(stored["ended_at"])

    def test_waiting_capture_session_can_expire(self):
        session_key = "test-waiting-expired"
        self._create_session_for_status_test(session_key)

        database.update_capture_session_status(
            session_key,
            "waiting",
        )

        updated = database.update_capture_session_status(
            session_key,
            "expired",
        )

        self.assertTrue(updated)

        stored = database.get_capture_session(session_key)
        self.assertEqual(stored["status"], "expired")
        self.assertIsNotNone(stored["ended_at"])

    def test_capturing_session_cannot_expire(self):
        session_key = "test-capturing-expired"
        self._create_session_for_status_test(session_key)

        database.update_capture_session_status(
            session_key,
            "capturing",
        )

        with self.assertRaises(ValueError):
            database.update_capture_session_status(
                session_key,
                "expired",
            )

        stored = database.get_capture_session(session_key)
        self.assertEqual(stored["status"], "capturing")
        self.assertIsNone(stored["ended_at"])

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

    def _create_listening_task_for_status_test(self, task_key):
        with database.get_connection() as connection:
            connection.execute("""
                INSERT INTO listening_tasks (
                    task_key,
                    norad_id,
                    satellite_name,
                    rise_at,
                    set_at,
                    low_hz,
                    high_hz,
                    center_frequency_hz
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                task_key,
                12345,
                "Test Satellite",
                "2030-01-01T10:00:00+00:00",
                "2030-01-01T11:00:00+00:00",
                145800000,
                145800000,
                145800000,
            ))

    def test_complete_capture_session_with_tasks_is_atomic(self):
        session_key = "atomic-completion-success"

        self._create_session_for_status_test(session_key)

        database.update_capture_session_status(
            session_key,
            "capturing",
        )

        self._create_listening_task_for_status_test(
            "atomic-task-pending",
        )
        self._create_listening_task_for_status_test(
            "atomic-task-active",
        )

        database.update_listening_task_status(
            "atomic-task-active",
            "active",
        )

        result = database.complete_capture_session_with_tasks(
            session_key,
            [
                {"task_key": "atomic-task-pending"},
                {"task_key": "atomic-task-active"},
            ],
        )

        self.assertTrue(result)

        stored_session = database.get_capture_session(
            session_key,
        )
        self.assertEqual(stored_session["status"], "completed")
        self.assertIsNotNone(stored_session["ended_at"])

        for task_key in (
            "atomic-task-pending",
            "atomic-task-active",
        ):
            stored_task = self._get_listening_task_status_row(
                task_key,
            )
            self.assertEqual(stored_task["status"], "completed")
            self.assertIsNotNone(stored_task["completed_at"])

    def test_complete_capture_session_preserves_skipped_task(self):
        session_key = "completion-skipped-task"

        self._create_session_for_status_test(session_key)

        database.update_capture_session_status(
            session_key,
            "capturing",
        )

        self._create_listening_task_for_status_test(
            "completion-valid-task",
        )
        self._create_listening_task_for_status_test(
            "completion-skipped-task",
        )

        database.update_listening_task_status(
            "completion-skipped-task",
            "skipped",
        )

        result = database.complete_capture_session_with_tasks(
            session_key,
            [
                {"task_key": "completion-valid-task"},
                {"task_key": "completion-skipped-task"},
            ],
        )

        self.assertTrue(result)

        stored_session = database.get_capture_session(
            session_key,
        )
        self.assertEqual(stored_session["status"], "completed")
        self.assertIsNotNone(stored_session["ended_at"])

        valid_task = self._get_listening_task_status_row(
            "completion-valid-task",
        )
        self.assertEqual(valid_task["status"], "completed")
        self.assertIsNotNone(valid_task["completed_at"])

        skipped_task = self._get_listening_task_status_row(
            "completion-skipped-task",
        )
        self.assertEqual(skipped_task["status"], "skipped")

    def test_complete_capture_session_allows_missing_task(self):
        session_key = "completion-missing-task"

        self._create_session_for_status_test(session_key)

        database.update_capture_session_status(
            session_key,
            "capturing",
        )

        result = database.complete_capture_session_with_tasks(
            session_key,
            [
                {"task_key": "nonexistent-task"},
            ],
        )

        self.assertTrue(result)

        stored_session = database.get_capture_session(
            session_key,
        )
        self.assertEqual(stored_session["status"], "completed")
        self.assertIsNotNone(stored_session["ended_at"])

    def test_complete_capture_session_rolls_back_on_database_error(self):
        import sqlite3

        session_key = "atomic-completion-rollback"

        self._create_session_for_status_test(session_key)

        database.update_capture_session_status(
            session_key,
            "capturing",
        )

        self._create_listening_task_for_status_test(
            "atomic-task-valid",
        )
        self._create_listening_task_for_status_test(
            "atomic-task-error",
        )

        with database.get_connection() as connection:
            connection.execute("""
                CREATE TRIGGER reject_task_completion
                BEFORE UPDATE OF status ON listening_tasks
                WHEN NEW.task_key = 'atomic-task-error'
                 AND NEW.status = 'completed'
                BEGIN
                    SELECT RAISE(ABORT, 'Simulated database error');
                END
            """)

        with self.assertRaises(sqlite3.IntegrityError):
            database.complete_capture_session_with_tasks(
                session_key,
                [
                    {"task_key": "atomic-task-valid"},
                    {"task_key": "atomic-task-error"},
                ],
            )

        stored_session = database.get_capture_session(
            session_key,
        )
        self.assertEqual(stored_session["status"], "capturing")
        self.assertIsNone(stored_session["ended_at"])

        for task_key in (
            "atomic-task-valid",
            "atomic-task-error",
        ):
            stored_task = self._get_listening_task_status_row(
                task_key,
            )
            self.assertEqual(stored_task["status"], "pending")
            self.assertIsNone(stored_task["completed_at"])

    def _get_listening_task_status_row(self, task_key):
        with database.get_connection() as connection:
            return connection.execute("""
                SELECT status, attempts, last_error,
                       started_at, completed_at
                FROM listening_tasks
                WHERE task_key = ?
            """, (task_key,)).fetchone()

    def test_listening_task_pending_to_active(self):
        task_key = "status-test-active"
        self._create_listening_task_for_status_test(task_key)

        result = database.update_listening_task_status(
            task_key,
            "active",
        )

        self.assertTrue(result)

        stored = self._get_listening_task_status_row(task_key)
        self.assertEqual(stored["status"], "active")
        self.assertEqual(stored["attempts"], 1)
        self.assertIsNotNone(stored["started_at"])
        self.assertIsNone(stored["completed_at"])
        self.assertIsNone(stored["last_error"])

    def test_listening_task_same_status_does_not_increment_attempts(self):
        task_key = "status-test-idempotent"
        self._create_listening_task_for_status_test(task_key)

        database.update_listening_task_status(task_key, "active")

        result = database.update_listening_task_status(
            task_key,
            "active",
        )

        self.assertFalse(result)

        stored = self._get_listening_task_status_row(task_key)
        self.assertEqual(stored["attempts"], 1)

    def test_listening_task_active_to_completed(self):
        task_key = "status-test-completed"
        self._create_listening_task_for_status_test(task_key)

        database.update_listening_task_status(task_key, "active")
        result = database.update_listening_task_status(
            task_key,
            "completed",
        )

        self.assertTrue(result)

        stored = self._get_listening_task_status_row(task_key)
        self.assertEqual(stored["status"], "completed")
        self.assertIsNotNone(stored["started_at"])
        self.assertIsNotNone(stored["completed_at"])
        self.assertEqual(stored["attempts"], 1)

    def test_listening_task_failure_and_reset(self):
        task_key = "status-test-retry"
        self._create_listening_task_for_status_test(task_key)

        database.update_listening_task_status(task_key, "active")
        database.update_listening_task_status(
            task_key,
            "failed",
            error="Test capture failure",
        )

        failed = self._get_listening_task_status_row(task_key)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["last_error"], "Test capture failure")

        database.update_listening_task_status(task_key, "pending")

        reset = self._get_listening_task_status_row(task_key)
        self.assertEqual(reset["status"], "pending")
        self.assertEqual(reset["attempts"], 1)
        self.assertIsNone(reset["started_at"])
        self.assertIsNone(reset["completed_at"])
        self.assertIsNone(reset["last_error"])

    def test_listening_task_allows_pending_to_completed(self):
        task_key = "status-test-invalid"
        self._create_listening_task_for_status_test(task_key)

        database.update_listening_task_status(
            task_key,
            "completed",
        )

        stored = self._get_listening_task_status_row(task_key)

        self.assertEqual(stored["status"], "completed")
        self.assertIsNotNone(stored["completed_at"])

    def test_listening_task_rejects_unknown_task(self):
        with self.assertRaises(KeyError):
            database.update_listening_task_status(
                "nonexistent-task",
                "active",
            )

    def test_listening_task_rejects_invalid_status(self):
        with self.assertRaises(ValueError):
            database.update_listening_task_status(
                "any-task",
                "capturing",
            )

    def _create_capture_session_for_segment_test(self, session_key):
        session = {
            "start_at": "2030-01-01T10:00:00+00:00",
            "end_at": "2030-01-01T11:00:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 145700000,
            "high_hz": 145900000,
            "bandwidth_hz": 200000,
            "task_count": 1,
            "satellite_count": 1,
            "tasks": [],
        }
        database.create_capture_session(session, session_key)

    def test_create_and_read_capture_segment(self):
        session_key = "segment-test-create"
        self._create_capture_session_for_segment_test(session_key)

        metadata = {
            "format": "complex64",
            "source": "test",
        }

        segment_id = database.create_capture_segment(
            session_key,
            segment_index=1,
            sample_rate_hz=2400000,
            center_frequency_hz=145800000,
            device_name="RTL-SDR",
            gain_db=30.0,
            metadata=metadata,
        )

        segment = database.get_capture_segment(segment_id)

        self.assertIsNotNone(segment)
        self.assertEqual(segment["capture_session_key"], session_key)
        self.assertEqual(segment["segment_index"], 1)
        self.assertEqual(segment["status"], "planned")
        self.assertEqual(segment["sample_rate_hz"], 2400000)
        self.assertEqual(segment["center_frequency_hz"], 145800000)
        self.assertEqual(segment["device_name"], "RTL-SDR")
        self.assertEqual(segment["gain_db"], 30.0)
        self.assertEqual(segment["metadata"], metadata)

    def test_capture_segment_auto_increment_index(self):
        session_key = "segment-test-index"
        self._create_capture_session_for_segment_test(session_key)

        first_id = database.create_capture_segment(
            session_key,
            segment_index=None,
        )
        second_id = database.create_capture_segment(
            session_key,
            segment_index=None,
        )

        first = database.get_capture_segment(first_id)
        second = database.get_capture_segment(second_id)

        self.assertEqual(first["segment_index"], 1)
        self.assertEqual(second["segment_index"], 2)

    def test_get_capture_segments_returns_ordered_segments(self):
        session_key = "segment-test-order"
        self._create_capture_session_for_segment_test(session_key)

        database.create_capture_segment(
            session_key,
            segment_index=3,
        )
        database.create_capture_segment(
            session_key,
            segment_index=1,
        )
        database.create_capture_segment(
            session_key,
            segment_index=2,
        )

        segments = database.get_capture_segments(session_key)

        self.assertEqual(
            [segment["segment_index"] for segment in segments],
            [1, 2, 3],
        )

    def test_capture_segment_status_lifecycle_and_file_metadata(self):
        session_key = "segment-test-lifecycle"
        self._create_capture_session_for_segment_test(session_key)

        segment_id = database.create_capture_segment(
            session_key,
            segment_index=1,
        )

        started_at = "2030-01-01T10:00:00+00:00"
        ended_at = "2030-01-01T10:05:00+00:00"

        recording = database.update_capture_segment_status(
            segment_id,
            "recording",
            started_at=started_at,
            sample_rate_hz=2400000,
            center_frequency_hz=145800000,
            device_name="RTL-SDR",
            gain_db=30.0,
        )

        self.assertTrue(recording)

        segment = database.get_capture_segment(segment_id)

        self.assertEqual(segment["status"], "recording")
        self.assertEqual(segment["started_at"], started_at)
        self.assertIsNone(segment["ended_at"])

        completed = database.update_capture_segment_status(
            segment_id,
            "completed",
            ended_at=ended_at,
            iq_file_path="/tmp/test_capture.iq",
            file_size_bytes=1024000,
        )

        self.assertTrue(completed)

        segment = database.get_capture_segment(segment_id)

        self.assertEqual(segment["status"], "completed")
        self.assertEqual(segment["started_at"], started_at)
        self.assertEqual(segment["ended_at"], ended_at)
        self.assertEqual(
            segment["iq_file_path"],
            "/tmp/test_capture.iq",
        )
        self.assertEqual(segment["file_size_bytes"], 1024000)
        self.assertEqual(segment["sample_rate_hz"], 2400000)
        self.assertEqual(segment["center_frequency_hz"], 145800000)
        self.assertEqual(segment["device_name"], "RTL-SDR")
        self.assertEqual(segment["gain_db"], 30.0)

    def test_capture_segment_rejects_invalid_status_transition(self):
        session_key = "segment-test-invalid-transition"
        self._create_capture_session_for_segment_test(session_key)

        segment_id = database.create_capture_segment(
            session_key,
            segment_index=1,
        )

        with self.assertRaises(ValueError):
            database.update_capture_segment_status(
                segment_id,
                "completed",
            )

        segment = database.get_capture_segment(segment_id)
        self.assertEqual(segment["status"], "planned")

    def test_capture_segment_rejects_invalid_status(self):
        session_key = "segment-test-invalid-status"
        self._create_capture_session_for_segment_test(session_key)

        segment_id = database.create_capture_segment(
            session_key,
            segment_index=1,
        )

        with self.assertRaises(ValueError):
            database.update_capture_segment_status(
                segment_id,
                "capturing",
            )

        segment = database.get_capture_segment(segment_id)
        self.assertEqual(segment["status"], "planned")

    def test_capture_segment_rejects_missing_session(self):
        with self.assertRaises(ValueError):
            database.create_capture_segment(
                "nonexistent-capture-session",
                segment_index=1,
            )

    def test_capture_segment_rejects_zero_index(self):
        session_key = "segment-test-zero-index"
        self._create_capture_session_for_segment_test(session_key)

        with self.assertRaises(ValueError):
            database.create_capture_segment(
                session_key,
                segment_index=0,
            )

    def test_capture_segment_same_status_returns_false(self):
        session_key = "segment-test-idempotent"
        self._create_capture_session_for_segment_test(session_key)

        segment_id = database.create_capture_segment(
            session_key,
            segment_index=1,
        )

        result = database.update_capture_segment_status(
            segment_id,
            "planned",
        )

        self.assertFalse(result)

    def test_capture_segment_missing_id_returns_false(self):
        result = database.update_capture_segment_status(
            999999,
            "recording",
        )

        self.assertFalse(result)

    def test_capture_segment_rejects_transition_from_completed(self):
        session_key = "segment-test-terminal"
        self._create_capture_session_for_segment_test(session_key)

        segment_id = database.create_capture_segment(
            session_key,
            segment_index=1,
        )

        database.update_capture_segment_status(
            segment_id,
            "recording",
        )
        database.update_capture_segment_status(
            segment_id,
            "completed",
        )

        with self.assertRaises(ValueError):
            database.update_capture_segment_status(
                segment_id,
                "recording",
            )

        segment = database.get_capture_segment(segment_id)
        self.assertEqual(segment["status"], "completed")

    def test_radio_frequency_reconciliation_removes_stale_status_and_rows(self):
        original = {
            12345: [
                {
                    "low_hz": 145800000,
                    "high_hz": 145800000,
                    "source": "satnogs",
                    "mode": "FM",
                    "status": "active",
                },
                {
                    "low_hz": 145900000,
                    "high_hz": 145900000,
                    "source": "satnogs",
                    "mode": "GMSK",
                    "status": "active",
                },
                {
                    "low_hz": 146000000,
                    "high_hz": 146000000,
                    "source": "amsat",
                    "mode": "FM",
                    "status": "active",
                },
            ]
        }

        database.save_radio_frequencies(original)

        updated = {
            12345: [
                {
                    "low_hz": 145800000,
                    "high_hz": 145800000,
                    "source": "satnogs",
                    "mode": "FM",
                    "status": "inactive",
                },
                {
                    "low_hz": 146000000,
                    "high_hz": 146000000,
                    "source": "amsat",
                    "mode": "FM",
                    "status": "active",
                },
            ]
        }

        database.save_radio_frequencies(
            updated,
            reconcile_sources={"satnogs"},
        )

        with database.get_connection() as connection:
            rows = connection.execute("""
                SELECT source, low_hz, mode, status
                FROM radio_frequencies
                WHERE norad_id = ?
                ORDER BY source, low_hz
            """, (12345,)).fetchall()

        records = {
            (
                row["source"],
                row["low_hz"],
                row["mode"],
                row["status"],
            )
            for row in rows
        }

        self.assertIn(
            ("satnogs", 145800000.0, "FM", "inactive"),
            records,
        )

        self.assertNotIn(
            ("satnogs", 145800000.0, "FM", "active"),
            records,
        )

        self.assertNotIn(
            ("satnogs", 145900000.0, "GMSK", "active"),
            records,
        )

        self.assertIn(
            ("amsat", 146000000.0, "FM", "active"),
            records,
        )

    def test_radio_frequency_reconciliation_handles_empty_source_snapshot(self):
        original = {
            12345: [
                {
                    "low_hz": 145800000,
                    "high_hz": 145800000,
                    "source": "satnogs",
                    "mode": "FM",
                    "status": "active",
                },
                {
                    "low_hz": 146000000,
                    "high_hz": 146000000,
                    "source": "amsat",
                    "mode": "FM",
                    "status": "active",
                },
            ]
        }

        database.save_radio_frequencies(original)

        database.save_radio_frequencies(
            {},
            reconcile_sources={"satnogs"},
        )

        with database.get_connection() as connection:
            rows = connection.execute("""
                SELECT source
                FROM radio_frequencies
                WHERE norad_id = ?
            """, (12345,)).fetchall()

        sources = {row["source"] for row in rows}

        self.assertNotIn("satnogs", sources)
        self.assertIn("amsat", sources)

    def test_active_capture_task_keys_excludes_terminal_sessions(self):
        session_template = {
            "start_at": "2026-12-01T12:00:00+00:00",
            "end_at": "2026-12-01T12:10:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 145000000,
            "high_hz": 146000000,
            "bandwidth_hz": 2000000,
            "task_count": 1,
            "satellite_count": 1,
        }

        statuses = {
            "waiting": "waiting",
            "capturing": "capturing",
            "completed": "completed",
        }

        for task_key, final_status in statuses.items():
            session = {
                **session_template,
                "tasks": [{"task_key": task_key}],
            }

            created = database.create_capture_session(
                session,
                f"session-{task_key}",
            )
            self.assertTrue(created)

            if final_status in {"capturing", "completed"}:
                database.update_capture_session_status(
                    f"session-{task_key}",
                    "capturing",
                )

            if final_status == "completed":
                database.update_capture_session_status(
                    f"session-{task_key}",
                    "completed",
                )
            elif final_status == "waiting":
                database.update_capture_session_status(
                    f"session-{task_key}",
                    "waiting",
                )

            task_keys = database.get_active_capture_task_keys(
                now=datetime.fromisoformat("2026-12-01T12:05:00+00:00"),
            )

        self.assertEqual(
            task_keys,
            {"waiting", "capturing"},
        )

    def test_active_capture_task_keys_respects_retry_eligibility(self):
        now = datetime.fromisoformat(
            "2026-12-01T12:05:00+00:00"
        )

        cases = (
            (
                "future_retry",
                1,
                "2026-12-01T12:06:00+00:00",
                "2026-12-01T12:10:00+00:00",
            ),
            (
                "due_retry",
                1,
                "2026-12-01T12:04:00+00:00",
                "2026-12-01T12:10:00+00:00",
            ),
            (
                "exhausted_retry",
                3,
                "2026-12-01T12:06:00+00:00",
                "2026-12-01T12:10:00+00:00",
            ),
            (
                "no_retry",
                1,
                None,
                "2026-12-01T12:10:00+00:00",
            ),
            (
                "expired_session",
                1,
                "2026-12-01T12:03:00+00:00",
                "2026-12-01T12:04:00+00:00",
            ),
            (
                "retry_at_end",
                1,
                "2026-12-01T12:10:00+00:00",
                "2026-12-01T12:10:00+00:00",
            ),
            (
                "retry_after_end",
                1,
                "2026-12-01T12:11:00+00:00",
                "2026-12-01T12:10:00+00:00",
            ),
        )

        for task_key, attempts, retry_at, end_at in cases:
            session_key = f"session-{task_key}"

            session = {
                "start_at": "2026-12-01T12:00:00+00:00",
                "end_at": end_at,
                "center_frequency_hz": 145800000,
                "low_hz": 145000000,
                "high_hz": 146000000,
                "bandwidth_hz": 2000000,
                "task_count": 1,
                "satellite_count": 1,
                "tasks": [{"task_key": task_key}],
            }

            self.assertTrue(
                database.create_capture_session(
                    session,
                    session_key,
                )
            )

            with database.get_connection() as connection:
                connection.execute("""
                    UPDATE capture_sessions
                    SET status = 'failed',
                        attempts = ?,
                        max_attempts = 3,
                        next_retry_at = ?
                    WHERE session_key = ?
                """, (
                    attempts,
                    retry_at,
                    session_key,
                ))

        task_keys = database.get_active_capture_task_keys(
            now=now,
        )

        self.assertEqual(
            task_keys,
            {
                "future_retry",
                "due_retry",
                "exhausted_retry",
                "no_retry",
                "expired_session",
                "retry_at_end",
                "retry_after_end",
            },
        )

    def test_save_message_with_duplicate_dedupe_key_returns_existing_id(self):
        message = {
            "captured_at": "2026-12-05T12:00:00+00:00",
            "norad_id": 25544,
            "satellite_name": "ISS",
            "decoder": "test_decoder",
            "message_content": "Test message",
            "capture_segment_id": 123,
            "dedupe_key": "duplicate-test-key",
        }

        first_id = database.save_message(message)
        second_id = database.save_message(message)

        self.assertEqual(first_id, second_id)

        with database.get_connection() as connection:
            count = connection.execute(
                """
                SELECT COUNT(*)
                FROM messages
                WHERE dedupe_key = ?
                """,
                ("duplicate-test-key",),
            ).fetchone()[0]

        self.assertEqual(count, 1)

    def test_save_message_without_dedupe_key_allows_multiple_rows(self):
        message = {
            "captured_at": "2026-12-05T12:00:00+00:00",
            "norad_id": 25544,
            "satellite_name": "ISS",
            "message_content": "Legacy message",
        }

        first_id = database.save_message(message)
        second_id = database.save_message(message)

        self.assertNotEqual(first_id, second_id)

        with database.get_connection() as connection:
            count = connection.execute(
                """
                SELECT COUNT(*)
                FROM messages
                WHERE message_content = ?
                """,
                ("Legacy message",),
            ).fetchone()[0]

        self.assertEqual(count, 2)

    def test_decode_jobs_table_is_created(self):
        with database.get_connection() as connection:
            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(decode_jobs)"
                ).fetchall()
            }

        self.assertTrue({
            "id",
            "capture_segment_id",
            "capture_session_key",
            "norad_id",
            "decoder_name",
            "decoder_version",
            "status",
            "attempt_count",
            "last_error",
            "next_retry_at",
            "started_at",
            "completed_at",
            "created_at",
            "updated_at",
        }.issubset(columns))

    def test_decode_jobs_migration_is_idempotent(self):
        database.initialize_database()
        database.initialize_database()

        with database.get_connection() as connection:
            result = connection.execute(
                """
                SELECT COUNT(*)
                FROM sqlite_master
                WHERE type = 'table'
                  AND name = 'decode_jobs'
                """
            ).fetchone()[0]

        self.assertEqual(result, 1)

    def _create_decode_job_fixture(self):
        session_key = "decode-job-test-session"

        self._create_session_for_status_test(session_key)

        segment_id = database.create_capture_segment(
            session_key,
            segment_index=1,
        )

        job_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key=session_key,
            norad_id=25544,
            decoder_name="test-decoder",
            decoder_version="1.0",
        )

        return job_id, segment_id

    def test_live_queue_prioritizes_backlog_over_orbcomm(self):
        from app.decode_retry_executor import DecodeRetryExecutor
        from unittest.mock import Mock, call

        first, segment = self._create_decode_job_fixture()
        key = database.get_decode_job(first)["capture_session_key"]
        orbcomm = database.create_decode_job(
            segment, key, 41189, "orbcomm"
        )

        pipeline = Mock()
        pipeline.retry_decode_job.return_value = {"status": "partial"}
        executor = DecodeRetryExecutor(pipeline, live_priority=True)

        for _ in range(3):
            self.assertEqual(executor.execute_once()["selected"], 1)

        self.assertEqual(
            pipeline.retry_decode_job.call_args_list,
            [call(first), call(first), call(first)],
        )

        with database.get_connection() as conn:
            conn.execute(
                "UPDATE decode_jobs SET status='decoded' WHERE id=?",
                (first,),
            )

        self.assertEqual(executor.execute_once()["selected"], 1)
        self.assertEqual(
            pipeline.retry_decode_job.call_args_list[-1],
            call(orbcomm),
        )


    def test_create_decode_job_and_read_it(self):
        job_id, segment_id = self._create_decode_job_fixture()

        job = database.get_decode_job(job_id)

        self.assertIsNotNone(job)
        self.assertEqual(job["capture_segment_id"], segment_id)
        self.assertEqual(job["capture_session_key"], "decode-job-test-session")
        self.assertEqual(job["norad_id"], 25544)
        self.assertEqual(job["decoder_name"], "test-decoder")
        self.assertEqual(job["decoder_version"], "1.0")
        self.assertEqual(job["status"], "pending")
        self.assertEqual(job["attempt_count"], 0)

    def test_decode_job_persists_decode_context(self):
        _, segment_id = self._create_decode_job_fixture()

        decode_context = {
            "iq_file_path": "/tmp/test-recording.iq",
            "context": {
                "norad_id": 25545,
                "satellite_name": "TEST-SATELLITE",
                "frequency_hz": 145800000,
                "modulation": "AFSK",
                "protocol": "AX25",
            },
            "data_formats": ["ci8_interleaved"],
            "symbol_rate": 1200,
            "chunk_size": 4096,
        }

        job_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key="decode-job-test-session",
            norad_id=25545,
            decoder_name="test-decoder",
            decoder_version="1.0",
            decode_context=decode_context,
        )

        job = database.get_decode_job(job_id)

        self.assertEqual(
            json.loads(job["decode_context"]),
            decode_context,
        )

    def test_duplicate_decode_job_preserves_original_context(self):
        _, segment_id = self._create_decode_job_fixture()

        original_context = {
            "iq_file_path": "/tmp/original.iq",
            "symbol_rate": 1200,
        }

        arguments = {
            "capture_segment_id": segment_id,
            "capture_session_key": "decode-job-test-session",
            "norad_id": 25545,
            "decoder_name": "test-decoder",
            "decoder_version": "1.0",
        }

        first_id = database.create_decode_job(
            **arguments,
            decode_context=original_context,
        )

        before = database.get_decode_job(first_id)

        second_id = database.create_decode_job(
            **arguments,
            decode_context={
                "iq_file_path": "/tmp/different.iq",
                "symbol_rate": 9600,
            },
        )

        self.assertEqual(first_id, second_id)

        after = database.get_decode_job(second_id)

        self.assertEqual(after, before)

        self.assertEqual(
            json.loads(after["decode_context"]),
            original_context,
        )

    def test_decode_job_without_context_defaults_to_empty_json(self):
        job_id, _ = self._create_decode_job_fixture()

        job = database.get_decode_job(job_id)

        self.assertEqual(
            json.loads(job["decode_context"]),
            {},
        )

    def test_decode_job_rejects_invalid_context(self):
        _, segment_id = self._create_decode_job_fixture()

        before = database.get_decode_jobs_for_segment(
            segment_id
        )

        for invalid_context in (
            [],
            "invalid context",
            123,
            {"frequency_hz": float("nan")},
            {"frequency_hz": float("inf")},
            {"frequency_hz": float("-inf")},
        ):
            with self.subTest(context=invalid_context):
                with self.assertRaises(ValueError):
                    database.create_decode_job(
                        capture_segment_id=segment_id,
                        capture_session_key="decode-job-test-session",
                        norad_id=25545,
                        decoder_name="test-decoder",
                        decoder_version="1.0",
                        decode_context=invalid_context,
                    )

        self.assertEqual(
            database.get_decode_jobs_for_segment(
                segment_id
            ),
            before,
        )

    def test_decode_context_migration_preserves_existing_job(self):
        job_id, segment_id = self._create_decode_job_fixture()

        self.assertTrue(database.start_decode_job(job_id))

        self.assertTrue(
            database.finish_decode_job(
                job_id,
                "failed",
                error="Failure before schema migration",
            )
        )

        original_job = database.get_decode_job(job_id)

        with database.get_connection() as connection:
            connection.execute(
                "ALTER TABLE decode_jobs "
                "DROP COLUMN decode_context"
            )

            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(decode_jobs)"
                )
            }

        self.assertNotIn("decode_context", columns)

        database.initialize_database()

        migrated_job = database.get_decode_job(job_id)

        self.assertEqual(migrated_job, original_job)

        self.assertEqual(
            json.loads(migrated_job["decode_context"]),
            {},
        )

        database.initialize_database()

        self.assertEqual(
            database.get_decode_job(job_id),
            migrated_job,
        )

        with database.get_connection() as connection:
            integrity = connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0]

            foreign_key_errors = connection.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()

        self.assertEqual(integrity, "ok")
        self.assertEqual(foreign_key_errors, [])

    def _restore_legacy_decode_jobs_schema(self):
        with database.get_connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            schema = connection.execute(
                """
                SELECT sql
                FROM sqlite_master
                WHERE type = 'table'
                  AND name = 'decode_jobs'
                """
            ).fetchone()["sql"]

            legacy_schema = schema.replace(
                "CREATE TABLE decode_jobs",
                "CREATE TABLE decode_jobs_legacy",
                1,
            )

            # SQLite may quote the table name after a rename.
            legacy_schema = legacy_schema.replace(
                'CREATE TABLE "decode_jobs"',
                "CREATE TABLE decode_jobs_legacy",
                1,
            )

            import re

            legacy_schema = re.sub(
                r"signal_key TEXT NOT NULL DEFAULT '',\s*",
                "",
                legacy_schema,
                count=1,
            )

            legacy_schema = re.sub(
                r"decoder_version,\s*signal_key",
                "decoder_version",
                legacy_schema,
                count=1,
            )

            self.assertNotIn("signal_key", legacy_schema)
            self.assertIn(
                "CREATE TABLE decode_jobs_legacy",
                legacy_schema,
            )

            columns = [
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(decode_jobs)"
                )
                if row["name"] != "signal_key"
            ]

            column_sql = ", ".join(
                f'"{name}"' for name in columns
            )

            connection.execute(legacy_schema)

            connection.execute(
                f"""
                INSERT INTO decode_jobs_legacy ({column_sql})
                SELECT {column_sql}
                FROM decode_jobs
                """
            )

            connection.execute("DROP TABLE decode_jobs")

            connection.execute(
                """
                ALTER TABLE decode_jobs_legacy
                RENAME TO decode_jobs
                """
            )

            connection.execute(
                """
                UPDATE sqlite_sequence
                SET seq = 10000
                WHERE name = 'decode_jobs'
                """
            )

    def test_signal_key_migration_preserves_existing_jobs(self):
        from app.signal_identity import build_signal_key

        legacy_id, segment_id = self._create_decode_job_fixture()

        context = {
            "norad_id": 25544,
            "frequency_hz": 145800000,
            "modulation": "AFSK",
            "protocol": "AX25",
        }

        saved_context = {
            "context": context,
            "data_formats": ["AX25"],
            "symbol_rate": 1200,
        }

        valid_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key="decode-job-test-session",
            norad_id=25544,
            decoder_name="migration-decoder",
            decoder_version="1.0",
            decode_context=saved_context,
        )

        self.assertTrue(database.start_decode_job(valid_id))

        self.assertTrue(
            database.finish_decode_job(
                valid_id,
                "failed",
                error="Failure before signal migration",
            )
        )

        original_jobs = {
            job_id: database.get_decode_job(job_id)
            for job_id in (legacy_id, valid_id)
        }

        self._restore_legacy_decode_jobs_schema()

        database.initialize_database()

        expected_keys = {
            legacy_id: f"legacy:{legacy_id}",
            valid_id: build_signal_key(
                context,
                data_formats=["AX25"],
                symbol_rate=1200,
            ),
        }

        for job_id, original in original_jobs.items():
            with self.subTest(job_id=job_id):
                migrated = database.get_decode_job(job_id)

                self.assertEqual(
                    migrated.pop("signal_key"),
                    expected_keys[job_id],
                )

                original.pop("signal_key")

                self.assertEqual(migrated, original)

        migrated_jobs = database.get_decode_jobs_for_segment(
            segment_id
        )

        self.assertEqual(len(migrated_jobs), 2)

        database.initialize_database()

        self.assertEqual(
            database.get_decode_jobs_for_segment(segment_id),
            migrated_jobs,
        )

        with database.get_connection() as connection:
            integrity = connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0]

            foreign_key_errors = connection.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()

            indexes = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA index_list(decode_jobs)"
                )
            }

        self.assertEqual(integrity, "ok")
        self.assertEqual(foreign_key_errors, [])

        self.assertIn(
            "idx_decode_jobs_status_retry",
            indexes,
        )

        self.assertIn(
            "idx_decode_jobs_segment",
            indexes,
        )

        new_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key="decode-job-test-session",
            norad_id=25544,
            decoder_name="new-decoder",
            decoder_version="1.0",
            signal_key="c" * 64,
        )

        self.assertGreater(new_id, 10000)

    def test_signal_key_migration_rolls_back_on_failure(self):
        from unittest.mock import patch

        job_id, _ = self._create_decode_job_fixture()

        self._restore_legacy_decode_jobs_schema()

        with database.get_connection() as connection:
            original_job = dict(
                connection.execute(
                    "SELECT * FROM decode_jobs WHERE id = ?",
                    (job_id,),
                ).fetchone()
            )

            original_schema = connection.execute(
                """
                SELECT sql
                FROM sqlite_master
                WHERE type = 'table'
                  AND name = 'decode_jobs'
                """
            ).fetchone()["sql"]

        # Fail after signal migration and index creation.
        with patch.object(
            database,
            "_migrate_capture_sessions_expired",
            side_effect=RuntimeError(
                "Simulated schema migration failure"
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Simulated schema migration failure",
            ):
                database.initialize_database()

        with database.get_connection() as connection:
            restored_job = dict(
                connection.execute(
                    "SELECT * FROM decode_jobs WHERE id = ?",
                    (job_id,),
                ).fetchone()
            )

            restored_schema = connection.execute(
                """
                SELECT sql
                FROM sqlite_master
                WHERE type = 'table'
                  AND name = 'decode_jobs'
                """
            ).fetchone()["sql"]

            temporary_table = connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE name = 'decode_jobs_new'
                """
            ).fetchone()

            sequence = connection.execute(
                """
                SELECT seq
                FROM sqlite_sequence
                WHERE name = 'decode_jobs'
                """
            ).fetchone()["seq"]

            integrity = connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0]

            foreign_key_errors = connection.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()

        self.assertEqual(restored_job, original_job)
        self.assertEqual(restored_schema, original_schema)

        self.assertNotIn("signal_key", restored_job)
        self.assertIsNone(temporary_table)
        self.assertEqual(sequence, 10000)

        self.assertEqual(integrity, "ok")
        self.assertEqual(foreign_key_errors, [])

        database.initialize_database()

        migrated_job = database.get_decode_job(job_id)

        self.assertEqual(
            migrated_job["signal_key"],
            f"legacy:{job_id}",
        )

    def test_create_decode_job_rejects_whitespace_decoder_name(self):
        _, segment_id = self._create_decode_job_fixture()

        with self.assertRaises(ValueError):
            database.create_decode_job(
                capture_segment_id=segment_id,
                capture_session_key="decode-job-test-session",
                norad_id=25545,
                decoder_name="   ",
                decoder_version="1.0",
            )

    def test_duplicate_decode_job_returns_existing_id(self):
        first_id, segment_id = self._create_decode_job_fixture()

        second_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key="decode-job-test-session",
            norad_id=25544,
            decoder_name="test-decoder",
            decoder_version="1.0",
        )

        self.assertEqual(first_id, second_id)

        jobs = database.get_decode_jobs_for_segment(segment_id)
        self.assertEqual(len(jobs), 1)

    def test_concurrent_signal_job_creation_returns_same_id(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        _, segment_id = self._create_decode_job_fixture()

        barrier = Barrier(2)
        signal_key = "a" * 64

        def create_job(decoder_name, decoder_version):
            barrier.wait(timeout=5)

            return database.create_decode_job(
                capture_segment_id=segment_id,
                capture_session_key="decode-job-test-session",
                norad_id=25544,
                decoder_name=decoder_name,
                decoder_version=decoder_version,
                signal_key=signal_key,
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(
                create_job,
                "decoder-a",
                "1.0",
            )

            second = executor.submit(
                create_job,
                "decoder-b",
                "2.0",
            )

            first_id = first.result(timeout=40)
            second_id = second.result(timeout=40)

        self.assertEqual(first_id, second_id)

        jobs = database.get_decode_jobs_for_segment(segment_id)

        signal_jobs = [
            job
            for job in jobs
            if job["signal_key"] == signal_key
        ]

        self.assertEqual(len(signal_jobs), 1)
        self.assertEqual(signal_jobs[0]["id"], first_id)
        self.assertEqual(len(jobs), 2)

    def test_different_signals_create_independent_jobs(self):
        _, segment_id = self._create_decode_job_fixture()

        first_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key="decode-job-test-session",
            norad_id=25544,
            decoder_name="test-decoder",
            decoder_version="1.0",
            signal_key="a" * 64,
        )

        second_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key="decode-job-test-session",
            norad_id=25544,
            decoder_name="test-decoder",
            decoder_version="1.0",
            signal_key="b" * 64,
        )

        self.assertNotEqual(first_id, second_id)

        self.assertTrue(database.start_decode_job(first_id))

        self.assertTrue(
            database.finish_decode_job(first_id, "decoded")
        )

        first_job = database.get_decode_job(first_id)
        second_job = database.get_decode_job(second_id)

        self.assertEqual(first_job["status"], "decoded")
        self.assertEqual(first_job["attempt_count"], 1)

        self.assertEqual(second_job["status"], "pending")
        self.assertEqual(second_job["attempt_count"], 0)

        jobs = database.get_decode_jobs_for_segment(segment_id)

        self.assertEqual(len(jobs), 3)

    def test_concurrent_decode_job_claim_has_single_winner(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        job_id, _ = self._create_decode_job_fixture()

        barrier = Barrier(2)

        def claim_job():
            barrier.wait(timeout=5)

            return database.start_decode_job(job_id)

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(claim_job)
            second = executor.submit(claim_job)

            results = [
                first.result(timeout=40),
                second.result(timeout=40),
            ]

        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 1)

        job = database.get_decode_job(job_id)

        self.assertEqual(job["status"], "processing")
        self.assertEqual(job["attempt_count"], 1)

        self.assertIsNotNone(job["started_at"])

    def test_start_decode_job_increments_attempt_count(self):
        job_id, _ = self._create_decode_job_fixture()

        self.assertTrue(database.start_decode_job(job_id))

        job = database.get_decode_job(job_id)
        self.assertEqual(job["status"], "processing")
        self.assertEqual(job["attempt_count"], 1)
        self.assertIsNotNone(job["started_at"])

    def test_non_retryable_decode_failure_is_terminal(self):
        job_id, _ = self._create_decode_job_fixture()

        self.assertTrue(
            database.start_decode_job(job_id)
        )

        self.assertTrue(
            database.finish_decode_job(
                job_id,
                "failed",
                error="Original IQ recording is missing",
                retryable=False,
            )
        )

        job = database.get_decode_job(job_id)

        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 1)
        self.assertIsNone(job["next_retry_at"])

        self.assertEqual(
            job["last_error"],
            "Original IQ recording is missing",
        )

        self.assertFalse(
            database.start_decode_job(job_id)
        )

        retryable_ids = {
            row["id"]
            for row in database.get_retryable_decode_jobs(
                now="2099-01-01T00:00:00+00:00"
            )
        }

        self.assertNotIn(job_id, retryable_ids)

        self.assertEqual(
            database.get_decode_job(job_id),
            job,
        )

    def test_decode_job_retry_backoff_and_terminal_failure(self):
        job_id, _ = self._create_decode_job_fixture()

        for attempt, expected_delay in (
            (1, 60),
            (2, 300),
            (3, None),
        ):
            self.assertTrue(
                database.start_decode_job(job_id)
            )

            self.assertTrue(
                database.finish_decode_job(
                    job_id,
                    "failed",
                    error=f"Failure on attempt {attempt}",
                )
            )

            job = database.get_decode_job(job_id)

            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["attempt_count"], attempt)
            self.assertEqual(
                job["last_error"],
                f"Failure on attempt {attempt}",
            )

            self.assertFalse(
                database.start_decode_job(job_id)
            )

            if expected_delay is None:
                self.assertIsNone(job["next_retry_at"])

                retryable_ids = {
                    row["id"]
                    for row in database.get_retryable_decode_jobs()
                }

                self.assertNotIn(job_id, retryable_ids)
                continue

            self.assertIsNotNone(job["next_retry_at"])

            completed_at = datetime.fromisoformat(
                job["completed_at"]
            )

            retry_at = datetime.fromisoformat(
                job["next_retry_at"]
            )

            self.assertEqual(
                (retry_at - completed_at).total_seconds(),
                expected_delay,
            )

            retryable_before = {
                row["id"]
                for row in database.get_retryable_decode_jobs(
                    now=completed_at.isoformat()
                )
            }

            self.assertNotIn(job_id, retryable_before)

            retryable_at_boundary = {
                row["id"]
                for row in database.get_retryable_decode_jobs(
                    now=retry_at.isoformat()
                )
            }

            self.assertIn(job_id, retryable_at_boundary)

            self._make_decode_retry_due(job_id)

        final_job = database.get_decode_job(job_id)

        self.assertEqual(final_job["attempt_count"], 3)
        self.assertEqual(final_job["status"], "failed")
        self.assertIsNone(final_job["next_retry_at"])

        self.assertFalse(
            database.start_decode_job(job_id)
        )

        self.assertEqual(
            database.get_decode_job(job_id),
            final_job,
        )

    def _make_decode_retry_due(self, job_id):
        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE decode_jobs
                SET next_retry_at = ?
                WHERE id = ?
                  AND status = 'failed'
                """,
                ("2000-01-01T00:00:00+00:00", job_id),
            )

    def test_failed_decode_job_can_be_retried(self):
        job_id, _ = self._create_decode_job_fixture()

        self.assertTrue(database.start_decode_job(job_id))
        self.assertTrue(
            database.finish_decode_job(
                job_id,
                "failed",
                error="Temporary decoder failure",
            )
        )

        failed_job = database.get_decode_job(job_id)
        self.assertEqual(failed_job["status"], "failed")
        self.assertEqual(failed_job["attempt_count"], 1)
        self.assertEqual(
            failed_job["last_error"],
            "Temporary decoder failure",
        )

        self.assertIsNotNone(failed_job["next_retry_at"])

        self.assertFalse(database.start_decode_job(job_id))

        self._make_decode_retry_due(job_id)

        self.assertTrue(database.start_decode_job(job_id))

        retried_job = database.get_decode_job(job_id)
        self.assertEqual(retried_job["status"], "processing")
        self.assertEqual(retried_job["attempt_count"], 2)
        self.assertIsNone(retried_job["last_error"])

    def test_completed_decode_job_cannot_be_restarted(self):
        job_id, _ = self._create_decode_job_fixture()

        self.assertTrue(database.start_decode_job(job_id))
        self.assertTrue(
            database.finish_decode_job(job_id, "decoded")
        )

        self.assertFalse(database.start_decode_job(job_id))

        job = database.get_decode_job(job_id)
        self.assertEqual(job["status"], "decoded")
        self.assertEqual(job["attempt_count"], 1)

    def test_finish_decode_job_rejects_invalid_status(self):
        job_id, _ = self._create_decode_job_fixture()

        with self.assertRaises(ValueError):
            database.finish_decode_job(job_id, "pending")

    def test_finish_decode_job_requires_processing_status(self):
        job_id, _ = self._create_decode_job_fixture()

        self.assertFalse(
            database.finish_decode_job(job_id, "decoded")
        )

        job = database.get_decode_job(job_id)
        self.assertEqual(job["status"], "pending")

    def test_retryable_decode_jobs_returns_pending_and_failed(self):
        first_id, _ = self._create_decode_job_fixture()

        self.assertTrue(database.start_decode_job(first_id))
        self.assertTrue(
            database.finish_decode_job(
                first_id,
                "failed",
                error="Temporary failure",
            )
        )

        second_id = database.create_decode_job(
            capture_segment_id=database.get_decode_job(first_id)[
                "capture_segment_id"
            ],
            capture_session_key="decode-job-test-session",
            norad_id=25545,
            decoder_name="test-decoder",
            decoder_version="1.0",
        )

        self._make_decode_retry_due(first_id)
        retryable = database.get_retryable_decode_jobs()

        self.assertEqual(
            {job["id"] for job in retryable},
            {first_id, second_id},
        )

    def test_recover_interrupted_decode_job_applies_backoff(self):
        job_id, _ = self._create_decode_job_fixture()

        for attempt, expected_delay in (
            (1, 60),
            (2, 300),
            (3, None),
        ):
            if attempt > 1:
                self._make_decode_retry_due(job_id)

            self.assertTrue(
                database.start_decode_job(job_id)
            )

            before = database.get_decode_job(job_id)

            self.assertEqual(before["status"], "processing")
            self.assertEqual(before["attempt_count"], attempt)

            recovered = database.recover_interrupted_decode_jobs(
                now=before["started_at"]
            )

            self.assertEqual(recovered, 1)

            job = database.get_decode_job(job_id)

            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["attempt_count"], attempt)

            self.assertEqual(
                job["last_error"],
                "Decode interrupted by application restart.",
            )

            self.assertEqual(
                job["started_at"],
                before["started_at"],
            )

            if expected_delay is None:
                self.assertIsNone(job["next_retry_at"])

                self.assertFalse(
                    database.start_decode_job(job_id)
                )
            else:
                retry_at = datetime.fromisoformat(
                    job["next_retry_at"]
                )

                completed_at = datetime.fromisoformat(
                    job["completed_at"]
                )

                self.assertEqual(
                    (retry_at - completed_at).total_seconds(),
                    expected_delay,
                )

                self.assertFalse(
                    database.start_decode_job(job_id)
                )

    def test_recover_interrupted_decode_jobs_preserves_other_statuses(self):
        job_id, _ = self._create_decode_job_fixture()

        for status in (
            "pending",
            "decoded",
            "partial",
            "unsupported",
            "failed",
        ):
            with self.subTest(status=status):
                with database.get_connection() as connection:
                    connection.execute(
                        """
                        UPDATE decode_jobs
                        SET status = ?
                        WHERE id = ?
                        """,
                        (status, job_id),
                    )

                before = database.get_decode_job(job_id)

                recovered = database.recover_interrupted_decode_jobs()

                self.assertEqual(recovered, 0)

                self.assertEqual(
                    database.get_decode_job(job_id),
                    before,
                )

    def test_recover_interrupted_decode_jobs_is_idempotent(self):
        job_id, _ = self._create_decode_job_fixture()

        self.assertTrue(
            database.start_decode_job(job_id)
        )

        self.assertEqual(
            database.recover_interrupted_decode_jobs(),
            1,
        )

        before = database.get_decode_job(job_id)

        self.assertEqual(
            database.recover_interrupted_decode_jobs(),
            0,
        )

        self.assertEqual(
            database.get_decode_job(job_id),
            before,
        )

    def test_recover_stale_decode_job(self):
        job_id, _ = self._create_decode_job_fixture()
        self.assertTrue(database.start_decode_job(job_id))

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE decode_jobs
                SET started_at = ?
                WHERE id = ?
                """,
                ("2030-01-01T11:39:00+00:00", job_id),
            )

        recovered = database.recover_stale_decode_jobs(
            now="2030-01-01T12:00:00+00:00"
        )

        self.assertEqual(recovered, 1)

        job = database.get_decode_job(job_id)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 1)
        self.assertEqual(
            job["last_error"],
            "Decode job abandoned: processing timeout exceeded",
        )
        self.assertEqual(
            job["next_retry_at"],
            "2030-01-01T12:01:00+00:00",
        )

    def test_recover_stale_decode_job_second_attempt(self):
        job_id, _ = self._create_decode_job_fixture()

        self.assertTrue(database.start_decode_job(job_id))

        self.assertTrue(
            database.finish_decode_job(
                job_id,
                "failed",
                error="First attempt failed",
            )
        )

        self._make_decode_retry_due(job_id)

        self.assertTrue(database.start_decode_job(job_id))

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE decode_jobs
                SET started_at = ?
                WHERE id = ?
                """,
                ("2030-01-01T11:39:00+00:00", job_id),
            )

        recovered = database.recover_stale_decode_jobs(
            now="2030-01-01T12:00:00+00:00"
        )

        self.assertEqual(recovered, 1)

        job = database.get_decode_job(job_id)

        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 2)

        self.assertEqual(
            job["next_retry_at"],
            "2030-01-01T12:05:00+00:00",
        )

        self.assertEqual(
            job["last_error"],
            "Decode job abandoned: processing timeout exceeded",
        )

        self.assertFalse(database.start_decode_job(job_id))

    def test_recover_stale_decode_job_third_attempt_is_terminal(self):
        job_id, _ = self._create_decode_job_fixture()

        for attempt in range(1, 4):
            if attempt > 1:
                self._make_decode_retry_due(job_id)

            self.assertTrue(
                database.start_decode_job(job_id)
            )

            if attempt < 3:
                self.assertTrue(
                    database.finish_decode_job(
                        job_id,
                        "failed",
                        error=f"Attempt {attempt} failed",
                    )
                )

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE decode_jobs
                SET started_at = ?
                WHERE id = ?
                """,
                ("2030-01-01T11:39:00+00:00", job_id),
            )

        recovered = database.recover_stale_decode_jobs(
            now="2030-01-01T12:00:00+00:00"
        )

        self.assertEqual(recovered, 1)

        job = database.get_decode_job(job_id)

        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 3)
        self.assertIsNone(job["next_retry_at"])

        self.assertEqual(
            job["last_error"],
            "Decode job abandoned: processing timeout exceeded",
        )

        self.assertFalse(database.start_decode_job(job_id))

        retryable_ids = {
            row["id"]
            for row in database.get_retryable_decode_jobs(
                now="2030-01-02T12:00:00+00:00"
            )
        }

        self.assertNotIn(job_id, retryable_ids)

        self.assertEqual(
            database.recover_stale_decode_jobs(
                now="2030-01-02T12:00:00+00:00"
            ),
            0,
        )

        self.assertEqual(
            database.get_decode_job(job_id),
            job,
        )

    def test_recover_stale_decode_jobs_preserves_recent_job(self):
        job_id, _ = self._create_decode_job_fixture()
        self.assertTrue(database.start_decode_job(job_id))

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE decode_jobs
                SET started_at = ?
                WHERE id = ?
                """,
                ("2030-01-01T11:50:00+00:00", job_id),
            )

        recovered = database.recover_stale_decode_jobs(
            now="2030-01-01T12:00:00+00:00"
        )

        self.assertEqual(recovered, 0)

        job = database.get_decode_job(job_id)
        self.assertEqual(job["status"], "processing")
        self.assertEqual(job["attempt_count"], 1)

    def test_recover_stale_decode_jobs_preserves_completed_job(self):
        job_id, _ = self._create_decode_job_fixture()
        self.assertTrue(database.start_decode_job(job_id))
        self.assertTrue(
            database.finish_decode_job(job_id, "decoded")
        )

        recovered = database.recover_stale_decode_jobs(
            now="2030-01-01T12:00:00+00:00"
        )

        self.assertEqual(recovered, 0)

        job = database.get_decode_job(job_id)
        self.assertEqual(job["status"], "decoded")
        self.assertEqual(job["attempt_count"], 1)

    def test_decode_job_rejects_mismatched_session_key(self):
        first_session_key = "decode-job-first-session"
        second_session_key = "decode-job-second-session"

        self._create_session_for_status_test(first_session_key)
        self._create_session_for_status_test(second_session_key)

        segment_id = database.create_capture_segment(
            first_session_key,
            segment_index=1,
        )

        with self.assertRaises(ValueError):
            database.create_decode_job(
                capture_segment_id=segment_id,
                capture_session_key=second_session_key,
                norad_id=25544,
                decoder_name="test-decoder",
                decoder_version="1.0",
            )

        jobs = database.get_decode_jobs_for_segment(segment_id)
        self.assertEqual(jobs, [])

    def test_deleting_capture_segment_cascades_decode_jobs(self):
        job_id, segment_id = self._create_decode_job_fixture()

        self.assertIsNotNone(database.get_decode_job(job_id))

        with database.get_connection() as connection:
            connection.execute(
                "DELETE FROM capture_segments WHERE id = ?",
                (segment_id,),
            )

        self.assertIsNone(database.get_decode_job(job_id))

    def test_deleting_capture_session_cascades_decode_jobs(self):
        job_id, _ = self._create_decode_job_fixture()

        self.assertIsNotNone(database.get_decode_job(job_id))

        with database.get_connection() as connection:
            connection.execute(
                """
                DELETE FROM capture_sessions
                WHERE session_key = ?
                """,
                ("decode-job-test-session",),
            )

        self.assertIsNone(database.get_decode_job(job_id))

    def test_decode_job_cannot_start_before_retry_time(self):
        job_id, _ = self._create_decode_job_fixture()

        self.assertTrue(database.start_decode_job(job_id))

        self.assertTrue(
            database.finish_decode_job(
                job_id,
                "failed",
                error="Temporary failure",
                next_retry_at="2099-01-01T00:00:00+00:00",
            )
        )

        self.assertFalse(database.start_decode_job(job_id))

        job = database.get_decode_job(job_id)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 1)

    def test_retryable_decode_jobs_excludes_future_retries(self):
        job_id, _ = self._create_decode_job_fixture()

        self.assertTrue(database.start_decode_job(job_id))

        self.assertTrue(
            database.finish_decode_job(
                job_id,
                "failed",
                error="Temporary failure",
                next_retry_at="2099-01-01T00:00:00+00:00",
            )
        )

        retryable = database.get_retryable_decode_jobs()

        self.assertNotIn(
            job_id,
            {job["id"] for job in retryable},
        )

    def test_decode_job_cannot_exceed_max_attempts(self):
        job_id, _ = self._create_decode_job_fixture()

        for attempt in range(1, 4):
            if attempt > 1:
                self._make_decode_retry_due(job_id)

            self.assertTrue(
                database.start_decode_job(job_id)
            )

            job = database.get_decode_job(job_id)

            self.assertEqual(job["status"], "processing")
            self.assertEqual(job["attempt_count"], attempt)

            self.assertTrue(
                database.finish_decode_job(
                    job_id,
                    "failed",
                    error=f"Failure on attempt {attempt}",
                )
            )

        before = database.get_decode_job(job_id)

        self.assertFalse(
            database.start_decode_job(job_id)
        )

        after = database.get_decode_job(job_id)

        self.assertEqual(after, before)
        self.assertEqual(after["status"], "failed")
        self.assertEqual(after["attempt_count"], 3)

    def test_retryable_decode_jobs_excludes_exhausted_jobs(self):
        job_id, _ = self._create_decode_job_fixture()

        for attempt in range(1, 4):
            if attempt > 1:
                self._make_decode_retry_due(job_id)

            retryable_ids = {
                job["id"]
                for job in database.get_retryable_decode_jobs()
            }

            self.assertIn(job_id, retryable_ids)

            self.assertTrue(
                database.start_decode_job(job_id)
            )

            self.assertTrue(
                database.finish_decode_job(
                    job_id,
                    "failed",
                    error=f"Failure on attempt {attempt}",
                )
            )

        retryable_ids = {
            job["id"]
            for job in database.get_retryable_decode_jobs()
        }

        self.assertNotIn(job_id, retryable_ids)

        job = database.get_decode_job(job_id)

        self.assertEqual(job["attempt_count"], 3)
        self.assertEqual(job["status"], "failed")

    def test_partial_and_unsupported_jobs_are_not_retryable(self):
        partial_id, segment_id = self._create_decode_job_fixture()

        unsupported_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key="decode-job-test-session",
            norad_id=25545,
            decoder_name="test-decoder",
            decoder_version="1.0",
        )

        for job_id, status in (
            (partial_id, "partial"),
            (unsupported_id, "unsupported"),
        ):
            self.assertTrue(database.start_decode_job(job_id))
            self.assertTrue(
                database.finish_decode_job(job_id, status)
            )

        retryable_ids = {
            job["id"]
            for job in database.get_retryable_decode_jobs()
        }

        self.assertNotIn(partial_id, retryable_ids)
        self.assertNotIn(unsupported_id, retryable_ids)

if __name__ == "__main__":
    unittest.main()
