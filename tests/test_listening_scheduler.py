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
                frequency_type TEXT NOT NULL DEFAULT 'range',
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
            "definition",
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

    def test_eqsl_unknown_exact_frequency(self):
        with sqlite3.connect(self.database_path) as db:
            db.execute("DELETE FROM radio_frequencies")
            db.execute("DELETE FROM satellite_passes")

            for norad in (68797, 12345):
                db.execute("""
                    INSERT INTO satellite_passes
                    (norad_id, satellite_name, rise_at, set_at,
                     max_elevation_deg)
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    norad, "Test Satellite",
                    "2030-01-01T10:00:00+00:00",
                    "2030-01-01T11:00:00+00:00", 45,
                ))

                for status, kind, frequency in (
                    ("unknown", "exact", 437200000),
                    ("unknown", "range", 437300000),
                    ("inactive", "exact", 437400000),
                ):
                    db.execute("""
                        INSERT INTO radio_frequencies
                        (norad_id, low_hz, high_hz, source,
                         mode, status, frequency_type)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (
                        norad, frequency, frequency,
                        "test", "CW", status, kind,
                    ))

        tasks = self.scheduler._load_tasks(
            datetime(2030, 1, 1, 9, tzinfo=timezone.utc)
        )

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["norad_id"], 68797)
        self.assertEqual(
            tasks[0]["center_frequency_hz"], 437200000
        )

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
                    "low_hz": 145800000.0,
                    "high_hz": 145800000.0,
                    "frequency_type": "range",
                    "mode": "GMSK",
                    "modulation": "GMSK",
                    "baudrate": 9600,
                    "framing": "AX.25",
                    "transmitter_name": "Telemetry",
                },
                {
                    "source": "satnogs",
                    "description": "Unstructured frequency record",
                    "low_hz": 145800000.0,
                    "high_hz": 145800000.0,
                    "frequency_type": "range",
                    "mode": "GMSK",
                    "modulation": None,
                    "baudrate": None,
                    "framing": None,
                    "transmitter_name": None,
                },
            ],
        )

        self.assertEqual(
            task["sources"],
            ["gr_satellites", "satnogs"],
        )

    def test_incomplete_frequency_is_excluded_but_range_is_preserved(self):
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
                frequency_type
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                12345,
                "Incomplete frequency record",
                145800000,
                145800000,
                "test",
                "GMSK",
                "active",
                "incomplete",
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

        transmitters = schedule[0]["transmitters"]

        self.assertEqual(len(transmitters), 2)
        self.assertTrue(
            all(
                transmitter["frequency_type"] == "range"
                for transmitter in transmitters
            )
        )
        self.assertNotIn(
            "Incomplete frequency record",
            [
                transmitter["description"]
                for transmitter in transmitters
            ],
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
        self.assertEqual(len(schedule[0]["transmitters"]), 2)

    def test_duplicate_passes_are_merged_and_frequencies_preserved(self):
        connection = sqlite3.connect(self.database_path)

        # Insert a duplicate prediction of the same physical pass.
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
                "2030-01-01T10:00:10+00:00",
                "2030-01-01T11:00:10+00:00",
                48.0,
            ),
        )

        # Add a second, distinct frequency band.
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
                "Second frequency band",
                435000000,
                435000000,
                "satnogs",
                "GMSK",
                "active",
            ),
        )

        connection.commit()
        connection.close()

        now = datetime(
            2030, 1, 1, 9, 0,
            tzinfo=timezone.utc,
        )

        schedule = self.scheduler._load_tasks(now)

        self.assertEqual(len(schedule), 2)

        frequency_bands = {
            (task["low_hz"], task["high_hz"])
            for task in schedule
        }

        self.assertEqual(
            frequency_bands,
            {
                (145800000, 145800000),
                (435000000, 435000000),
            },
        )

        self.assertTrue(
            all(
                task["rise_at"] == "2030-01-01T10:00:00+00:00"
                for task in schedule
            )
        )

    def test_frequency_range_overlapping_lower_boundary(self):
        connection = sqlite3.connect(self.database_path)

        connection.execute(
            """
            INSERT INTO radio_frequencies (
                norad_id, description, low_hz, high_hz,
                source, mode, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                12345,
                "Lower boundary overlap",
                400000,
                600000,
                "satnogs",
                "UNKNOWN",
                "active",
            ),
        )

        connection.commit()
        connection.close()

        now = datetime(2030, 1, 1, 9, 0, tzinfo=timezone.utc)
        schedule = self.scheduler._load_tasks(now)

        self.assertTrue(
            any(
                task["low_hz"] == 500000
                and task["high_hz"] == 600000
                for task in schedule
            )
        )

    def test_frequency_range_overlapping_upper_boundary(self):
        connection = sqlite3.connect(self.database_path)

        connection.execute(
            """
            INSERT INTO radio_frequencies (
                norad_id, description, low_hz, high_hz,
                source, mode, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                12345,
                "Upper boundary overlap",
                1700000000,
                1800000000,
                "satnogs",
                "UNKNOWN",
                "active",
            ),
        )

        connection.commit()
        connection.close()

        now = datetime(2030, 1, 1, 9, 0, tzinfo=timezone.utc)
        schedule = self.scheduler._load_tasks(now)

        self.assertTrue(
            any(
                task["low_hz"] == 1700000000
                and task["high_hz"] == 1766000000
                for task in schedule
            )
        )

if __name__ == "__main__":
    unittest.main()
