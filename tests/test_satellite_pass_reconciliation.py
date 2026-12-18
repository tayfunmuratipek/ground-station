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
                        attempts INTEGER NOT NULL DEFAULT 0,
                        max_attempts INTEGER NOT NULL DEFAULT 3,
                        next_retry_at TEXT,
                        metadata TEXT NOT NULL DEFAULT '{}'
                    )
                """)

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def test_completed_pass_is_not_recreated_after_orbit_refresh(self):
        task = dict(norad_id=12345, satellite_name="TEST", low_hz=145800000,
                    high_hz=145800000, center_frequency_hz=145800000,
                    rise_at="2030-01-01T10:00:00+00:00",
                    set_at="2030-01-01T10:10:00+00:00", max_elevation_deg=40)
        database.save_listening_tasks([task], database_path=self.database_path)
        with database.get_connection() as connection:
            connection.execute("UPDATE listening_tasks SET status='completed'")
        revised = dict(task, rise_at="2030-01-01T10:00:00.010000+00:00")
        result = database.save_listening_tasks([revised], database_path=self.database_path)
        self.assertEqual(result["inserted"], 0)
        with database.get_connection() as connection:
            rows = connection.execute("SELECT status, rise_at FROM listening_tasks").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "completed")
        self.assertEqual(rows[0]["rise_at"], task["rise_at"])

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
            "max_elevation_deg": 35.0,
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
        self.assertEqual(pass_row["max_elevation_deg"], 35.0)
        self.assertEqual(task_row["max_elevation_deg"], 35.0)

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

    def test_active_session_references_apply_chained_key_updates(self):
        session_key = "chained-reconciliation-session"

        with database.get_connection() as connection:
            connection.execute("""
                INSERT INTO capture_sessions (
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
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                session_key,
                "planned",
                "2030-01-01T10:00:00+00:00",
                "2030-01-01T11:00:00+00:00",
                145850000,
                145800000,
                145900000,
                100000,
                1,
                1,
                '{"tasks":[{"task_key":"old-key"}]}',
            ))

            database._update_active_session_references(
                connection,
                [
                    {
                        "old_task_key": "old-key",
                        "new_task_key": "intermediate-key",
                        "rise_at": "2030-01-01T10:01:00+00:00",
                        "set_at": "2030-01-01T11:01:00+00:00",
                        "satellite_name": "TEST SATELLITE INTERMEDIATE",
                        "max_elevation_deg": 45.0,
                    },
                    {
                        "old_task_key": "intermediate-key",
                        "new_task_key": "new-key",
                        "rise_at": "2030-01-01T10:02:00+00:00",
                        "set_at": "2030-01-01T11:02:00+00:00",
                        "satellite_name": "TEST SATELLITE FINAL",
                        "max_elevation_deg": 50.0,
                    },
                ],
            )

        stored_session = database.get_capture_session(session_key)

        stored_task = stored_session["metadata"]["tasks"][0]

        self.assertEqual(stored_task["task_key"], "new-key")
        self.assertEqual(
            stored_task["rise_at"],
            "2030-01-01T10:02:00+00:00",
        )
        self.assertEqual(
            stored_task["set_at"],
            "2030-01-01T11:02:00+00:00",
        )
        self.assertEqual(
            stored_task["satellite_name"],
            "TEST SATELLITE FINAL",
        )
        self.assertEqual(
            stored_task["max_elevation_deg"],
            50.0,
        )

    def test_multiple_pass_updates_scan_active_sessions_once(self):
        old_rise_1 = "2030-01-01T10:00:00+00:00"
        old_set_1 = "2030-01-01T11:00:00+00:00"
        old_rise_2 = "2030-01-02T10:00:00+00:00"
        old_set_2 = "2030-01-02T11:00:00+00:00"

        original_passes = [
            {
                "norad_id": 12345,
                "satellite": "TEST SATELLITE 1",
                "rise": old_rise_1,
                "set": old_set_1,
                "max_elevation_deg": 40.0,
                "sources": ["test"],
            },
            {
                "norad_id": 23456,
                "satellite": "TEST SATELLITE 2",
                "rise": old_rise_2,
                "set": old_set_2,
                "max_elevation_deg": 50.0,
                "sources": ["test"],
            },
        ]

        database.save_satellite_passes(original_passes)

        tasks = [
            {
                "norad_id": 12345,
                "satellite_name": "TEST SATELLITE 1",
                "rise_at": old_rise_1,
                "set_at": old_set_1,
                "low_hz": 145800000,
                "high_hz": 145900000,
                "center_frequency_hz": 145850000,
                "max_elevation_deg": 40.0,
                "modes": ["FM"],
                "mode_classification": {},
                "sources": ["test"],
                "transmitters": [],
            },
            {
                "norad_id": 23456,
                "satellite_name": "TEST SATELLITE 2",
                "rise_at": old_rise_2,
                "set_at": old_set_2,
                "low_hz": 145800000,
                "high_hz": 145900000,
                "center_frequency_hz": 145850000,
                "max_elevation_deg": 50.0,
                "modes": ["FM"],
                "mode_classification": {},
                "sources": ["test"],
                "transmitters": [],
            },
        ]

        result = database.save_listening_tasks(
            tasks,
            database_path=self.database_path,
        )
        self.assertEqual(result["inserted"], 2)

        updated_passes = [
            {
                "norad_id": 12345,
                "satellite": "TEST SATELLITE 1",
                "rise": "2030-01-01T10:02:00+00:00",
                "set": "2030-01-01T11:02:00+00:00",
                "max_elevation_deg": 45.0,
                "sources": ["test", "updated"],
            },
            {
                "norad_id": 23456,
                "satellite": "TEST SATELLITE 2",
                "rise": "2030-01-02T10:02:00+00:00",
                "set": "2030-01-02T11:02:00+00:00",
                "max_elevation_deg": 55.0,
                "sources": ["test", "updated"],
            },
        ]

        with patch.object(
            database,
            "_update_active_session_references",
            wraps=database._update_active_session_references,
        ) as update_mock:
            database.save_satellite_passes(updated_passes)

        update_mock.assert_called_once()
        self.assertEqual(len(update_mock.call_args.args[1]), 2)

if __name__ == "__main__":
    unittest.main()
