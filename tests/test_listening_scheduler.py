import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from app.listening_scheduler import ListeningScheduler


class ListeningSchedulerTransmitterTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "test.db"

        connection = sqlite3.connect(self.database_path)

        connection.executescript("""
            CREATE TABLE satellite_passes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                norad_id INTEGER NOT NULL,
                satellite_name TEXT NOT NULL,
                rise_at TEXT NOT NULL,
                set_at TEXT NOT NULL,
                max_elevation_deg REAL NOT NULL,
                sources TEXT
            );

            CREATE TABLE radio_frequencies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                norad_id INTEGER NOT NULL,
                description TEXT,
                low_hz REAL NOT NULL,
                high_hz REAL NOT NULL,
                source TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT '',
                modulation TEXT,
                baudrate INTEGER,
                framing TEXT,
                transmitter_name TEXT
            );
        """)

        connection.execute(
            """
            INSERT INTO satellite_passes (
                norad_id,
                satellite_name,
                rise_at,
                set_at,
                max_elevation_deg
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                12345,
                "Test Satellite",
                "2030-01-01T10:00:00+00:00",
                "2030-01-01T11:00:00+00:00",
                45.0,
            ),
        )

        transmitter_values = (
            12345,
            "Telemetry",
            145800000,
            145800000,
            "gr_satellites",
            "GMSK",
            "active",
            "GMSK",
            9600,
            "AX.25",
            "Telemetry",
        )

        connection.execute(
            """
            INSERT INTO radio_frequencies (
                norad_id,
                description,
                low_hz,
                high_hz,
                source,
                mode,
                status,
                modulation,
                baudrate,
                framing,
                transmitter_name
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            transmitter_values,
        )

        connection.execute(
            """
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
            """,
            (
                12345,
                "Unstructured frequency record",
                145800000,
                145800000,
                "satnogs",
                "GMSK",
                "active",
            ),
        )

        connection.commit()
        connection.close()

        self.scheduler = ListeningScheduler(
            database_path=self.database_path,
            output_path=Path(self.temp_dir.name) / "schedule.json",
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_transmitter_metadata_is_preserved(self):
        now = datetime(
            2030, 1, 1, 9, 0,
            tzinfo=timezone.utc,
        )

        schedule = self.scheduler._load_tasks(now)

        self.assertEqual(len(schedule), 1)

        task = schedule[0]

        self.assertEqual(
            task["transmitters"],
            [
                {
                    "source": "gr_satellites",
                    "description": "Telemetry",
                    "modulation": "GMSK",
                    "baudrate": 9600,
                    "framing": "AX.25",
                    "transmitter_name": "Telemetry",
                }
            ],
        )

        self.assertEqual(
            task["sources"],
            ["gr_satellites", "satnogs"],
        )

    def test_transmitter_metadata_is_deduplicated(self):
        connection = sqlite3.connect(self.database_path)

        connection.execute(
            """
            INSERT INTO radio_frequencies (
                norad_id,
                description,
                low_hz,
                high_hz,
                source,
                mode,
                status,
                modulation,
                baudrate,
                framing,
                transmitter_name
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                12345,
                "Telemetry",
                145800000,
                145800000,
                "gr_satellites",
                "GMSK",
                "active",
                "GMSK",
                9600,
                "AX.25",
                "Telemetry",
            ),
        )

        connection.commit()
        connection.close()

        now = datetime(
            2030, 1, 1, 9, 0,
            tzinfo=timezone.utc,
        )

        schedule = self.scheduler._load_tasks(now)

        self.assertEqual(len(schedule), 1)
        self.assertEqual(len(schedule[0]["transmitters"]), 1)


if __name__ == "__main__":
    unittest.main()
