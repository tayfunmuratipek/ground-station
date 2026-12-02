import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from app import database


class CaptureSegmentDatabaseTests(unittest.TestCase):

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

        database.initialize_database()

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def test_capture_segments_table_exists_with_expected_columns(self):
        with database.get_connection() as connection:
            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(capture_segments)"
                ).fetchall()
            }

        self.assertTrue({
            "id",
            "capture_session_key",
            "status",
            "started_at",
            "ended_at",
            "sample_rate_hz",
            "center_frequency_hz",
            "device_name",
            "gain_db",
            "iq_file_path",
            "file_size_bytes",
            "error_message",
            "metadata",
            "created_at",
            "updated_at",
        }.issubset(columns))

    def test_messages_table_has_capture_segment_id(self):
        with database.get_connection() as connection:
            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(messages)"
                ).fetchall()
            }

        self.assertIn("capture_segment_id", columns)

    def _create_test_session(self):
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

        session_key = "test-segment-session"

        database.create_capture_session(session, session_key)

        return session_key

    def test_create_capture_segment(self):
        session_key = self._create_test_session()

        segment_id = database.create_capture_segment(
            session_key,
            segment_index=1,
            sample_rate_hz=2048000,
            center_frequency_hz=145800000,
            device_name="RTL-SDR Blog V4L",
            gain_db=30.0,
            metadata={"test": True},
        )

        self.assertIsNotNone(segment_id)

        segment = database.get_capture_segment(segment_id)

        self.assertIsNotNone(segment)
        self.assertEqual(segment["capture_session_key"], session_key)
        self.assertEqual(segment["segment_index"], 1)
        self.assertEqual(segment["status"], "planned")
        self.assertEqual(segment["sample_rate_hz"], 2048000)
        self.assertEqual(segment["center_frequency_hz"], 145800000)
        self.assertEqual(segment["device_name"], "RTL-SDR Blog V4L")
        self.assertEqual(segment["gain_db"], 30.0)
        self.assertEqual(segment["metadata"], {"test": True})

    def test_get_capture_segments_returns_all_session_segments(self):
        session_key = self._create_test_session()

        first_id = database.create_capture_segment(
            session_key,
            segment_index=1,
        )
        second_id = database.create_capture_segment(
            session_key,
            segment_index=2,
        )

        segments = database.get_capture_segments(session_key)

        self.assertEqual(len(segments), 2)
        self.assertEqual(
            [segment["id"] for segment in segments],
            [first_id, second_id],
        )

    def test_create_capture_segment_allocates_next_index(self):
        session_key = self._create_test_session()

        first_id = database.create_capture_segment(
            session_key,
            segment_index=1,
        )
        second_id = database.create_capture_segment(
            session_key,
            segment_index=2,
        )
        third_id = database.create_capture_segment(
            session_key,
            segment_index=None,
        )

        first = database.get_capture_segment(first_id)
        second = database.get_capture_segment(second_id)
        third = database.get_capture_segment(third_id)

        self.assertEqual(first["segment_index"], 1)
        self.assertEqual(second["segment_index"], 2)
        self.assertEqual(third["segment_index"], 3)

    def test_get_capture_segment_returns_none_for_unknown_id(self):
        segment = database.get_capture_segment(999999)

        self.assertIsNone(segment)

    def test_capture_segment_status_transitions_to_recording_and_completed(self):
        session_key = self._create_test_session()

        segment_id = database.create_capture_segment(session_key)

        recording_started = "2030-01-01T10:00:00+00:00"
        recording_ended = "2030-01-01T10:05:00+00:00"

        updated = database.update_capture_segment_status(
            segment_id,
            "recording",
            started_at=recording_started,
        )

        self.assertTrue(updated)

        segment = database.get_capture_segment(segment_id)
        self.assertEqual(segment["status"], "recording")
        self.assertEqual(segment["started_at"], recording_started)

        updated = database.update_capture_segment_status(
            segment_id,
            "completed",
            ended_at=recording_ended,
            iq_file_path="/recordings/test-segment.iq",
            file_size_bytes=1024000,
        )

        self.assertTrue(updated)

        segment = database.get_capture_segment(segment_id)
        self.assertEqual(segment["status"], "completed")
        self.assertEqual(segment["ended_at"], recording_ended)
        self.assertEqual(
            segment["iq_file_path"],
            "/recordings/test-segment.iq",
        )
        self.assertEqual(segment["file_size_bytes"], 1024000)

    def test_capture_segment_rejects_invalid_status_transition(self):
        session_key = self._create_test_session()

        segment_id = database.create_capture_segment(session_key)

        with self.assertRaises(ValueError):
            database.update_capture_segment_status(
                segment_id,
                "completed",
            )

    def test_capture_segment_rejects_unknown_status(self):
        session_key = self._create_test_session()

        segment_id = database.create_capture_segment(session_key)

        with self.assertRaises(ValueError):
            database.update_capture_segment_status(
                segment_id,
                "unknown",
            )
    def test_concurrent_segment_creation_allocates_unique_indexes(self):
        session_key = self._create_test_session()

        def create_segment(_):
            return database.create_capture_segment(
                session_key,
                segment_index=None,
            )

        with ThreadPoolExecutor(max_workers=8) as executor:
            segment_ids = list(executor.map(create_segment, range(8)))

        segments = [
            database.get_capture_segment(segment_id)
            for segment_id in segment_ids
        ]

        indexes = sorted(
            segment["segment_index"]
            for segment in segments
        )

        self.assertEqual(indexes, list(range(1, 9)))

if __name__ == "__main__":
    unittest.main()
