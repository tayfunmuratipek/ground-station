import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch
from app.runtime_planner import RuntimePlanner


class TestRuntimePlanner(unittest.TestCase):

    def setUp(self):
        self.now = datetime(
            2026, 11, 30, 12, 0, 0,
            tzinfo=timezone.utc,
        )

    def make_task(self, norad_id, frequency, rise, set_offset):
        return {
            "task_key": f"task-{norad_id}-{rise}-{set_offset}",
            "norad_id": norad_id,
            "satellite_name": f"SAT-{norad_id}",
            "rise_at": (
                self.now + timedelta(seconds=rise)
            ).isoformat(),
            "set_at": (
                self.now + timedelta(seconds=set_offset)
            ).isoformat(),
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

        self.assertEqual(
            [task["task_key"] for task in session["tasks"]],
            [task["task_key"] for task in tasks],
        )

        self.assertEqual(
            session["tasks"][0]["low_hz"],
            tasks[0]["low_hz"],
        )

        self.assertEqual(
            session["tasks"][0]["high_hz"],
            tasks[0]["high_hz"],
        )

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
    def test_applies_frequency_tracking_to_selected_tasks(
        self,
        mock_get_tasks,
    ):
        task = self.make_task(10004, 145_800_000, 0, 300)

        task["transmitters"] = [{
            "source": "gr-satellites",
            "low_hz": 145_800_000,
            "high_hz": 145_800_000,
            "frequency_type": "exact",
        }]

        mock_get_tasks.return_value = [task]

        frequency_tracker = Mock()

        tracked_task = dict(task)
        tracked_task["transmitters"] = [{
            **task["transmitters"][0],
            "tracking_status": "tracked",
            "nominal_frequency_hz": 145_800_000.0,
            "correction_frequency_hz": 145_799_900.0,
        }]

        frequency_tracker.track_tasks.return_value = [
            tracked_task
        ]

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=600,
            frequency_tracker=frequency_tracker,
        )

        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "planned")

        frequency_tracker.track_tasks.assert_called_once_with(
            [task],
            at_time=self.now,
        )

        transmitter = (
            result["session"]["tasks"][0]["transmitters"][0]
        )

        self.assertEqual(
            transmitter["tracking_status"],
            "tracked",
        )
        self.assertEqual(
            transmitter["nominal_frequency_hz"],
            145_800_000.0,
        )
        self.assertEqual(
            transmitter["correction_frequency_hz"],
            145_799_900.0,
        )

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_preserves_untrackable_frequency_metadata(
        self,
        mock_get_tasks,
    ):
        task = self.make_task(10005, 145_800_000, 0, 300)

        task["transmitters"] = [{
            "source": "satnogs",
            "low_hz": 145_800_000,
            "high_hz": 145_900_000,
            "frequency_type": "range",
        }]

        mock_get_tasks.return_value = [task]

        frequency_tracker = Mock()

        tracked_task = dict(task)
        tracked_task["transmitters"] = [{
            **task["transmitters"][0],
            "tracking_status": "not_trackable",
            "tracking_reason": (
                "Frequency record is not an exact carrier."
            ),
            "correction_frequency_hz": None,
        }]

        frequency_tracker.track_tasks.return_value = [
            tracked_task
        ]

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=600,
            frequency_tracker=frequency_tracker,
        )

        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "planned")

        transmitter = (
            result["session"]["tasks"][0]["transmitters"][0]
        )

        self.assertEqual(transmitter["frequency_type"], "range")
        self.assertEqual(transmitter["low_hz"], 145_800_000)
        self.assertEqual(transmitter["high_hz"], 145_900_000)
        self.assertEqual(
            transmitter["tracking_status"],
            "not_trackable",
        )
        self.assertIsNone(
            transmitter["correction_frequency_hz"]
        )

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_returns_no_candidate_for_empty_database_result(
        self,
        mock_get_tasks,
    ):
        mock_get_tasks.return_value = []

        planner = RuntimePlanner()
        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "no_candidate")
        self.assertIsNone(result["session"])
        self.assertEqual(result["candidate_count"], 0)


if __name__ == "__main__":
    unittest.main()
