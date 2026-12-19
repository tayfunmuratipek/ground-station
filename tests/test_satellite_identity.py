import sqlite3
import tempfile
import unittest

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app.satellite_identity import has_identity_conflict
from app.listening_scheduler import ListeningScheduler
from app.runtime_planner import RuntimePlanner
from app.decoder_registry import DecoderRegistry


class SatelliteIdentityTests(unittest.TestCase):

    def test_missing_identity_metadata(self):
        for args in (
            (None, None, None, None),
            (None, "GREENCUBE", 436750000, 436750000),
            (53109, None, 436750000, 436750000),
            (53109, "GREENCUBE", None, 436750000),
            (53109, "GREENCUBE", 436750000, None),
        ):
            with self.subTest(args=args):
                self.assertFalse(has_identity_conflict(*args))

    def test_known_conflict(self):
        self.assertTrue(has_identity_conflict(
            53109, "GREENCUBE (IO-117)",
            436750000, 436750000
        ))

    def test_alias(self):
        self.assertTrue(has_identity_conflict(
            53109, "IO-117",
            436750000, 436750000
        ))

    def test_correct_greencube_frequency_preserved(self):
        self.assertFalse(has_identity_conflict(
            53106, "GREENCUBE",
            435310000, 435310000
        ))

    def test_mtcube_identity_preserved(self):
        self.assertFalse(has_identity_conflict(
            53109, "MTCUBE-2",
            436750000, 436750000
        ))

    def test_other_satellite_preserved(self):
        self.assertFalse(has_identity_conflict(
            12345, "Other satellite",
            436750000, 436750000
        ))

    def test_other_frequency_preserved(self):
        self.assertFalse(has_identity_conflict(
            53109, "GREENCUBE",
            435310000, 435310000
        ))

    def test_scheduler_rejects_conflicting_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.db"

            with sqlite3.connect(path) as db:
                db.executescript("""
                    CREATE TABLE satellite_passes (
                        norad_id INTEGER,
                        satellite_name TEXT,
                        rise_at TEXT,
                        set_at TEXT,
                        max_elevation_deg REAL
                    );

                    CREATE TABLE radio_frequencies (
                        norad_id INTEGER,
                        low_hz REAL,
                        high_hz REAL,
                        mode TEXT,
                        source TEXT,
                        description TEXT,
                        modulation TEXT,
                        baudrate INTEGER,
                        framing TEXT,
                        transmitter_name TEXT,
                        frequency_type TEXT,
                        status TEXT
                    );
                """)

                for norad, name, frequency in (
                    (53109, "GREENCUBE (IO-117)", 436750000),
                    (53106, "GREENCUBE", 435310000),
                    (12345, "Other satellite", 436750000),
                ):
                    db.execute(
                        "INSERT INTO satellite_passes VALUES "
                        "(?,?,?,?,?)",
                        (
                            norad, name,
                            "2030-01-01T10:00:00+00:00",
                            "2030-01-01T11:00:00+00:00",
                            45.0,
                        ),
                    )

                    db.execute(
                        "INSERT INTO radio_frequencies VALUES "
                        "(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            norad, frequency, frequency,
                            "FSK", "gr_satellites",
                            "Telemetry", "FSK", 1200,
                            "AX.25", "Downlink",
                            "exact", "definition",
                        ),
                    )

            scheduler = ListeningScheduler(
                database_path=path,
                output_path=Path(directory) / "schedule.json",
            )

            tasks = scheduler._load_tasks(
                datetime(2030, 1, 1, 9, tzinfo=timezone.utc)
            )

            self.assertEqual(
                {task["norad_id"] for task in tasks},
                {53106, 12345},
            )

    def test_runtime_rejects_stale_conflicting_task(self):
        now = datetime(
            2030, 1, 1, 10, tzinfo=timezone.utc
        )

        task = {
            "task_key": "identity-conflict",
            "norad_id": 53109,
            "satellite_name": "GREENCUBE (IO-117)",
            "rise_at": "2030-01-01T10:00:00+00:00",
            "set_at": "2030-01-01T10:05:00+00:00",
            "low_hz": 436750000,
            "high_hz": 436750000,
            "center_frequency_hz": 436750000,
            "max_elevation_deg": 45,
            "modes": ["AFSK"],
            "transmitters": [],
        }

        with patch(
            "app.runtime_planner.get_listening_tasks_in_window",
            return_value=[task],
        ), patch(
            "app.runtime_planner.get_active_capture_task_keys",
            return_value=set(),
        ):
            for planner in (
                RuntimePlanner(),
                RuntimePlanner(
                    decoder_registry=DecoderRegistry()
                ),
                RuntimePlanner(
                    decoder_registry=DecoderRegistry(),
                    live_backlog=lambda: 0,
                ),
            ):
                with self.subTest(planner=planner):
                    result = planner.build_plan(now)
                    self.assertEqual(
                        result["status"], "no_candidate"
                    )
                    self.assertIsNone(result["session"])


if __name__ == "__main__":
    unittest.main()
