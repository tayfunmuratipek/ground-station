import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app import database


class SatellitePassReconciliationTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

        self.database_path = (
            Path(self.temp_dir.name) / "test.db"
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
                    CREATE TABLE satellite_passes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        norad_id INTEGER NOT NULL,
                        satellite_name TEXT NOT NULL,
                        rise_at TEXT NOT NULL,
                        set_at TEXT NOT NULL,
                        max_elevation_deg REAL NOT NULL,
                        sources TEXT,
                        UNIQUE(norad_id, rise_at, set_at)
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
                        status TEXT NOT NULL DEFAULT 'pending',
                        attempts INTEGER NOT NULL DEFAULT 0,
                        last_error TEXT,
                        started_at TEXT,
                        completed_at TEXT,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                        transmitters TEXT NOT NULL DEFAULT '[]'
                    )
                """)

                connection.execute("""
                    CREATE TABLE capture_sessions (
                        session_key TEXT PRIMARY KEY,
                        status TEXT NOT NULL,
                        planned_start_at TEXT NOT NULL,
                        planned_end_at TEXT NOT NULL,
                        center_frequency_hz REAL NOT NULL,
                        low_hz REAL NOT NULL,
                        high_hz REAL NOT NULL,
                        bandwidth_hz INTEGER NOT NULL,
                        task_count INTEGER NOT NULL DEFAULT 0,
                        satellite_count INTEGER NOT NULL DEFAULT 0,
                        metadata TEXT NOT NULL DEFAULT '{}'
                    )
                """)

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def test_updated_pass_reconciles_pending_task(self):
        old_rise = "2030-01-01T10:00:00+00:00"
        old_set = "2030-01-01T11:00:00+00:00"

        new_rise = "2030-01-01T10:02:00+00:00"
        new_set = "2030-01-01T11:02:00+00:00"

        original_pass = {
            "norad_id": 12345,
            "satellite": "TEST SATELLITE",
            "rise": old_rise,
            "set": old_set,
            "max_elevation_deg": 40.0,
            "sources": ["test"],
        }

        database.save_satellite_passes([original_pass])

        task = {
            "norad_id": 12345,
            "satellite_name": "TEST SATELLITE",
            "rise_at": old_rise,
            "set_at": old_set,
            "low_hz": 145800000,
            "high_hz": 145900000,
            "center_frequency_hz": 145850000,
            "max_elevation_deg": 40.0,
            "modes": ["FM"],
            "mode_classification": {},
            "sources": ["test"],
            "transmitters": [],
        }

        result = database.save_listening_tasks(
            [task],
            database_path=self.database_path,
        )

        self.assertEqual(result["inserted"], 1)

        with database.get_connection() as connection:
            original_task = connection.execute("""
                SELECT id, task_key
                FROM listening_tasks
                WHERE norad_id = ?
            """, (12345,)).fetchone()

        updated_pass = {
            "norad_id": 12345,
            "satellite": "TEST SATELLITE",
            "rise": new_rise,
            "set": new_set,
            "max_elevation_deg": 45.0,
            "sources": ["test", "updated"],
        }

        inserted = database.save_satellite_passes(
            [updated_pass]
        )

        self.assertEqual(inserted, 0)

        with database.get_connection() as connection:
            pass_row = connection.execute("""
                SELECT rise_at, set_at, max_elevation_deg
                FROM satellite_passes
                WHERE norad_id = ?
            """, (12345,)).fetchone()

            task_row = connection.execute("""
                SELECT *
                FROM listening_tasks
                WHERE id = ?
            """, (original_task["id"],)).fetchone()

        self.assertEqual(pass_row["rise_at"], new_rise)
        self.assertEqual(pass_row["set_at"], new_set)
        self.assertEqual(pass_row["max_elevation_deg"], 45.0)

        self.assertEqual(task_row["rise_at"], new_rise)
        self.assertEqual(task_row["set_at"], new_set)
        self.assertEqual(task_row["status"], "pending")

        expected_task = dict(task)
        expected_task["rise_at"] = new_rise
        expected_task["set_at"] = new_set

        self.assertEqual(
            task_row["task_key"],
            database._task_key(expected_task),
        )

        self.assertEqual(
            task_row["id"],
            original_task["id"],
        )

    def test_updated_pass_preserves_active_session_task_reservation(self):
        old_rise = "2030-01-01T10:00:00+00:00"
        old_set = "2030-01-01T11:00:00+00:00"
        new_rise = "2030-01-01T10:02:00+00:00"
        new_set = "2030-01-01T11:02:00+00:00"

        original_pass = {
            "norad_id": 12345,
            "satellite": "TEST SATELLITE",
            "rise": old_rise,
            "set": old_set,
            "max_elevation_deg": 40.0,
            "sources": ["test"],
        }

        database.save_satellite_passes([original_pass])

        task = {
            "norad_id": 12345,
            "satellite_name": "TEST SATELLITE",
            "rise_at": old_rise,
            "set_at": old_set,
            "low_hz": 145800000,
            "high_hz": 145900000,
            "center_frequency_hz": 145850000,
            "max_elevation_deg": 40.0,
            "modes": ["FM"],
            "mode_classification": {},
            "sources": ["test"],
            "transmitters": [],
        }

        database.save_listening_tasks(
            [task],
            database_path=self.database_path,
        )

        old_task_key = database._task_key(task)

        session = {
            "start_at": old_rise,
            "end_at": old_set,
            "center_frequency_hz": 145850000,
            "low_hz": 145800000,
            "high_hz": 145900000,
            "bandwidth_hz": 100000,
            "task_count": 1,
            "satellite_count": 1,
            "tasks": [
                {
                    **task,
                    "task_key": old_task_key,
                }
            ],
        }

        session_key = "active-pass-reconciliation-session"

        self.assertTrue(
            database.create_capture_session(session, session_key)
        )

        self.assertIn(
            old_task_key,
            database.get_active_capture_task_keys(),
        )

        updated_pass = {
            "norad_id": 12345,
            "satellite": "TEST SATELLITE",
            "rise": new_rise,
            "set": new_set,
            "max_elevation_deg": 45.0,
            "sources": ["test", "updated"],
        }

        database.save_satellite_passes([updated_pass])

        updated_task = dict(task)
        updated_task["rise_at"] = new_rise
        updated_task["set_at"] = new_set
        new_task_key = database._task_key(updated_task)

        stored_session = database.get_capture_session(session_key)
        stored_tasks = stored_session["metadata"]["tasks"]

        self.assertEqual(
            stored_tasks[0]["task_key"],
            new_task_key,
        )

        active_task_keys = database.get_active_capture_task_keys()

        self.assertIn(new_task_key, active_task_keys)
        self.assertNotIn(old_task_key, active_task_keys)

if __name__ == "__main__":
    unittest.main()
