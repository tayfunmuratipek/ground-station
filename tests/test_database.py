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

    def test_complete_capture_session_rolls_back_on_invalid_task(self):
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
            "atomic-task-skipped",
        )

        database.update_listening_task_status(
            "atomic-task-skipped",
            "skipped",
        )

        with self.assertRaises(ValueError):
            database.complete_capture_session_with_tasks(
                session_key,
                [
                    {"task_key": "atomic-task-valid"},
                    {"task_key": "atomic-task-skipped"},
                ],
            )

        stored_session = database.get_capture_session(
            session_key,
        )
        self.assertEqual(stored_session["status"], "capturing")
        self.assertIsNone(stored_session["ended_at"])

        valid_task = self._get_listening_task_status_row(
            "atomic-task-valid",
        )
        self.assertEqual(valid_task["status"], "pending")
        self.assertIsNone(valid_task["completed_at"])

        skipped_task = self._get_listening_task_status_row(
            "atomic-task-skipped",
        )
        self.assertEqual(skipped_task["status"], "skipped")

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

if __name__ == "__main__":
    unittest.main()
