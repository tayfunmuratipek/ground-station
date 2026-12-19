import sqlite3
import unittest

from app.public_metadata import (
    merge_reception_metadata,
    reception_segment,
)


class PublicMetadataRefreshTest(unittest.TestCase):

    def test_fill_missing_fields(self):
        existing = {
            "id": "msg-1",
            "rf": {"snr_db": None},
        }
        fresh = {
            "id": "msg-1",
            "rf": {"snr_db": 4.5},
            "receiver": "RTL-SDR",
        }

        result = merge_reception_metadata(existing, fresh)

        self.assertEqual(result["rf"]["snr_db"], 4.5)
        self.assertEqual(result["receiver"], "RTL-SDR")
        self.assertIsNone(existing["rf"]["snr_db"])

    def test_preserve_recorded_values(self):
        existing = {
            "rf": {"snr_db": 0, "gain_db": 30},
            "crc_valid": False,
        }
        fresh = {
            "rf": {"snr_db": 10, "gain_db": 40},
            "crc_valid": True,
        }

        self.assertEqual(
            merge_reception_metadata(existing, fresh),
            existing,
        )

    def test_update_application_analysis(self):
        existing = {
            "application_telemetry": {"decoder_version": "0.1"}
        }
        fresh = {
            "application_telemetry": {"decoder_version": "0.2"}
        }

        self.assertEqual(
            merge_reception_metadata(existing, fresh),
            fresh,
        )

    def test_idempotent_merge(self):
        fresh = {
            "id": "msg-1",
            "rf": {"bandwidth_hz": 125000},
        }

        first = merge_reception_metadata({}, fresh)
        second = merge_reception_metadata(first, fresh)

        self.assertEqual(first, second)

    def test_preserve_identity(self):
        existing = {
            "id": "msg-1",
            "received_at": "original",
        }
        fresh = {
            "id": "msg-2",
            "received_at": "different",
        }

        self.assertEqual(
            merge_reception_metadata(existing, fresh),
            existing,
        )

    def test_direct_segment_reference(self):
        with sqlite3.connect(":memory:") as conn:
            conn.row_factory = sqlite3.Row

            conn.execute("""
                CREATE TABLE capture_segments (
                    id INTEGER PRIMARY KEY,
                    capture_session_key TEXT,
                    started_at TEXT,
                    ended_at TEXT
                )
            """)

            conn.executemany(
                "INSERT INTO capture_segments VALUES (?, ?, ?, ?)",
                [
                    (1, "session", "01:00", "01:10"),
                    (2, "session", "01:10", "01:20"),
                ],
            )

            row = {
                "capture_segment_id": 1,
                "capture_session_key": "session",
                "captured_at": "01:15",
            }

            self.assertEqual(
                reception_segment(conn, row)["id"], 1
            )

            row["capture_segment_id"] = None

            self.assertEqual(
                reception_segment(conn, row)["id"], 2
            )

            row["capture_segment_id"] = 1
            row["capture_session_key"] = "other"

            self.assertIsNone(reception_segment(conn, row))


if __name__ == "__main__":
    unittest.main()
