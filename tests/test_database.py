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


if __name__ == "__main__":
    unittest.main()
