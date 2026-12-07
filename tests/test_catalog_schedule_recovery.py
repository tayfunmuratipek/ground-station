from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from app import database
from app.listening_scheduler import ListeningScheduler
from app.radio_catalog import RadioCatalog
from app.runtime_planner import RuntimePlanner


class TestCatalogScheduleRecovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root / "station.db"
        self.enterContext(patch.object(database, "DATABASE_PATH", self.db))
        database.initialize_database()
        self.now = datetime.now(timezone.utc)
        self.catalog = RadioCatalog(self.root / "cache", Mock())
        self.catalog.session.get.return_value.configure_mock(
            status_code=200, headers={}, links={},
        )
        self.scheduler = ListeningScheduler(self.db, self.root / "schedule.json")

    def test_bad_satnogs_and_amsat_responses_leave_previous_snapshots_intact(self):
        cases = (
            (self.catalog.satnogs_cache_path, self.catalog._load_satnogs_records,
             '[{"norad_cat_id":25544,"downlink_low":145800000}]',
             '{"detail":"temporarily unavailable"}'),
            (self.catalog.amsat_cache_path, self.catalog._load_amsat_records,
             "norad_id,downlink,beacon\n25544,145.800,\n",
             "invalid,header\nfoo,bar\n"),
        )
        for path, load, previous, response in cases:
            with self.subTest(path=path.name):
                path.write_text(previous, encoding="utf-8")
                self.catalog.session.get.return_value.text = response
                with patch.object(self.catalog, "_cache_is_fresh", return_value=False):
                    self.assertEqual(len(load()), 1)
                self.assertEqual(path.read_text(encoding="utf-8"), previous)

    def test_invalid_fresh_cache_is_replaced_by_valid_response(self):
        path = self.catalog.satnogs_cache_path
        path.write_text("<html>outage</html>", encoding="utf-8")
        valid = '[{"norad_cat_id":25544,"downlink_low":145800000}]'
        self.catalog.session.get.return_value.text = valid

        self.assertEqual(self.catalog._load_satnogs_records()[0]["norad_cat_id"], 25544)
        self.assertEqual(path.read_text(encoding="utf-8"), valid)

    def test_invalid_response_without_cache_is_not_published(self):
        self.catalog.session.get.return_value.text = "<html>outage</html>"
        with self.assertRaises(ValueError):
            self.catalog._load_satnogs_records()
        self.assertFalse(self.catalog.satnogs_cache_path.exists())

    def seed_schedule(self):
        self.rise = self.now - timedelta(seconds=30)
        self.end = self.now + timedelta(minutes=5)
        with database.get_connection() as connection:
            connection.execute("""
                INSERT INTO satellite_passes(
                    norad_id, satellite_name, rise_at, set_at, max_elevation_deg
                ) VALUES (25544, 'Test', ?, ?, 20)
            """, (self.rise.isoformat(), self.end.isoformat()))
        self.frequency = {
            "low_hz": 145_800_000,
            "high_hz": 145_800_000,
            "source": "satnogs",
            "mode": "FM",
            "status": "active",
            "frequency_type": "exact",
        }
        database.save_radio_frequencies({25544: [self.frequency]})
        self.assertEqual(len(self.scheduler.generate_schedule()["tasks"]), 1)

    def pending(self):
        return database.get_listening_tasks_in_window(self.now, self.end)

    def test_catalog_removal_excludes_task_from_planner_and_return_reopens_it(self):
        self.seed_schedule()
        task, = self.pending()
        self.assertEqual(RuntimePlanner().build_plan(now=self.now)["status"], "planned")

        database.save_radio_frequencies({}, reconcile_sources={"satnogs"})
        self.assertEqual(self.scheduler.generate_schedule()["tasks"], [])
        self.assertEqual(self.pending(), [])
        self.assertEqual(RuntimePlanner().build_plan(now=self.now)["status"], "no_candidate")

        database.save_radio_frequencies({25544: [self.frequency]})
        self.scheduler.generate_schedule()
        restored, = self.pending()
        self.assertEqual(restored["task_key"], task["task_key"])

    def test_remaining_source_keeps_the_same_task_selectable(self):
        self.seed_schedule()
        task, = self.pending()
        other_source = {**self.frequency, "source": "amsat"}
        database.save_radio_frequencies(
            {25544: [other_source]}, reconcile_sources={"satnogs"},
        )
        self.scheduler.generate_schedule()
        updated, = self.pending()
        self.assertEqual(updated["task_key"], task["task_key"])
        self.assertEqual(updated["sources"], ["amsat"])

    def test_catalog_removal_preserves_reserved_task(self):
        self.seed_schedule()
        task, = self.pending()
        session = RuntimePlanner().build_plan(now=self.now)["session"]
        database.create_capture_session(session, "reservation")
        database.save_radio_frequencies({}, reconcile_sources={"satnogs"})
        self.scheduler.generate_schedule()
        remaining, = self.pending()
        self.assertEqual(remaining["task_key"], task["task_key"])
        self.assertEqual(RuntimePlanner().build_plan(now=self.now)["status"], "no_candidate")

    def test_failed_database_sync_does_not_publish_new_json(self):
        self.seed_schedule()
        previous = self.scheduler.output_path.read_bytes()
        database.save_radio_frequencies({}, reconcile_sources={"satnogs"})
        with patch("app.listening_scheduler.save_listening_tasks", side_effect=OSError):
            with self.assertRaises(OSError):
                self.scheduler.generate_schedule()
        self.assertEqual(self.scheduler.output_path.read_bytes(), previous)
