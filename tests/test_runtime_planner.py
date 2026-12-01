import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from app.runtime_planner import RuntimePlanner


class TestRuntimePlanner(unittest.TestCase):

    def setUp(self):
        self.now = datetime(
            2026, 11, 30, 12, 0, 0,
            tzinfo=timezone.utc,
        )

    def make_task(self, norad_id, frequency, rise, set_offset):
        return {
            "norad_id": norad_id,
            "satellite_name": f"SAT-{norad_id}",
            "rise_at": (self.now + timedelta(seconds=rise)).isoformat(),
            "set_at": (self.now + timedelta(seconds=set_offset)).isoformat(),
            "low_hz": frequency,
            "high_hz": frequency,
            "center_frequency_hz": frequency,
            "max_elevation_deg": 45,
            "modes": ["GMSK"],
        }

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_builds_session_for_sequential_tasks(self, mock_get_tasks):
        tasks = [
            self.make_task(10001, 145_800_000, 0, 300),
            self.make_task(10002, 145_900_000, 360, 660),
        ]
        mock_get_tasks.return_value = tasks

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=600,
        )

        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["candidate_count"], 2)

        session = result["session"]
        self.assertEqual(session["task_count"], 2)
        self.assertEqual(session["satellite_count"], 2)
        self.assertEqual(session["start_at"], tasks[0]["rise_at"])
        self.assertEqual(session["end_at"], tasks[1]["set_at"])
        self.assertEqual(len(session["tasks"]), 2)

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_preserves_transmitters_in_session(self, mock_get_tasks):
        transmitters = [
            {
                "source": "SatNOGS",
                "description": "Telemetry transmitter",
                "modulation": "GMSK",
                "baudrate": 9600,
                "framing": "AX.25",
                "transmitter_name": "TX-1",
            }
        ]

        task = self.make_task(10003, 145_800_000, 0, 300)
        task["transmitters"] = transmitters
        mock_get_tasks.return_value = [task]

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=600,
        )

        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "planned")
        self.assertEqual(
            result["session"]["tasks"][0]["transmitters"],
            transmitters,
        )

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_preserves_task_frequency_range_in_session(self, mock_get_tasks):
        task = self.make_task(10004, 145_800_000, 0, 300)
        task["low_hz"] = 145_750_000
        task["high_hz"] = 145_850_000

        mock_get_tasks.return_value = [task]

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=600,
        )

        result = planner.build_plan(now=self.now)

        session_task = result["session"]["tasks"][0]

        self.assertEqual(session_task["low_hz"], 145_750_000)
        self.assertEqual(session_task["high_hz"], 145_850_000)

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_returns_no_candidate_for_empty_database_result(self, mock_get_tasks):
        mock_get_tasks.return_value = []

        planner = RuntimePlanner()
        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "no_candidate")
        self.assertIsNone(result["session"])
        self.assertEqual(result["candidate_count"], 0)


if __name__ == "__main__":
    unittest.main()
