import unittest

from datetime import datetime, timezone

from app.capture_segment_planner import CaptureSegmentPlanner


class CaptureSegmentPlannerTests(unittest.TestCase):

    def setUp(self):
        self.planner = CaptureSegmentPlanner(
            segment_duration_seconds=60,
        )

    def make_session(self):
        return {
            "start_at": "2026-12-03T10:00:00+00:00",
            "end_at": "2026-12-03T10:02:10+00:00",
            "center_frequency_hz": 145_000_000,
            "low_hz": 144_000_000,
            "high_hz": 146_000_000,
            "bandwidth_hz": 2_000_000,
            "tasks": [
                {
                    "task_key": "task-a",
                    "satellite_name": "PCSAT",
                    "norad_id": 26931,
                    "rise_at": "2026-12-03T10:00:00+00:00",
                    "set_at": "2026-12-03T10:00:45+00:00",
                    "transmitters": [
                        {
                            "frequency_hz": 145_827_000,
                            "tracking_status": "tracked",
                            "correction_frequency_hz": 145_829_963.6,
                        }
                    ],
                },
                {
                    "task_key": "task-b",
                    "satellite_name": "ISS",
                    "norad_id": 25544,
                    "rise_at": "2026-12-03T10:00:45+00:00",
                    "set_at": "2026-12-03T10:02:10+00:00",
                    "transmitters": [
                        {
                            "frequency_hz": 145_800_000,
                            "tracking_status": "not_trackable",
                            "correction_frequency_hz": None,
                        }
                    ],
                },
            ],
        }

    def test_balanced_live_plan_spreads_short_final_window(self):
        session = {
            **self.make_session(),
            "start_at": "2026-12-15T17:06:10.862309+00:00",
            "end_at": "2026-12-15T17:14:15.407257+00:00",
            "balance_live_segments": True,
        }
        segments = self.planner.plan_segments(session)["segments"]

        self.assertEqual(len(segments), 9)
        self.assertEqual(segments[0]["start_at"], session["start_at"])
        self.assertEqual(segments[-1]["end_at"], session["end_at"])
        for previous, current in zip(segments, segments[1:]):
            self.assertEqual(previous["end_at"], current["start_at"])
        for segment in segments:
            self.assertAlmostEqual(segment["duration_seconds"], 53.8383276, places=5)

    def test_splits_session_into_consecutive_segments(self):
        result = self.planner.plan_segments(
            self.make_session()
        )

        self.assertEqual(result["segment_count"], 3)

        segments = result["segments"]

        self.assertEqual(
            [segment["duration_seconds"] for segment in segments],
            [60.0, 60.0, 10.0],
        )

        self.assertEqual(
            segments[0]["start_at"],
            "2026-12-03T10:00:00+00:00",
        )

        self.assertEqual(
            segments[-1]["end_at"],
            "2026-12-03T10:02:10+00:00",
        )

        for previous, current in zip(
            segments,
            segments[1:],
        ):
            self.assertEqual(
                previous["end_at"],
                current["start_at"],
            )

    def test_only_overlapping_tasks_are_included(self):
        result = self.planner.plan_segments(
            self.make_session()
        )

        segments = result["segments"]

        self.assertEqual(
            [task["task_key"] for task in segments[0]["tasks"]],
            ["task-a", "task-b"],
        )

        self.assertEqual(
            [task["task_key"] for task in segments[1]["tasks"]],
            ["task-b"],
        )

        self.assertEqual(
            [task["task_key"] for task in segments[2]["tasks"]],
            ["task-b"],
        )

    def test_task_ending_at_segment_boundary_is_excluded(self):
        session = self.make_session()

        session["tasks"] = [
            {
                "task_key": "task-a",
                "rise_at": "2026-12-03T10:00:00+00:00",
                "set_at": "2026-12-03T10:01:00+00:00",
            },
        ]

        result = self.planner.plan_segments(session)

        self.assertEqual(
            [task["task_key"] for task in result["segments"][0]["tasks"]],
            ["task-a"],
        )

        self.assertEqual(
            result["segments"][1]["tasks"],
            [],
        )

    def test_task_starting_at_segment_boundary_is_included(self):
        session = self.make_session()

        session["tasks"] = [
            {
                "task_key": "task-b",
                "rise_at": "2026-12-03T10:01:00+00:00",
                "set_at": "2026-12-03T10:02:10+00:00",
            },
        ]

        result = self.planner.plan_segments(session)

        self.assertEqual(
            result["segments"][0]["tasks"],
            [],
        )

        self.assertEqual(
            [task["task_key"] for task in result["segments"][1]["tasks"]],
            ["task-b"],
        )

    def test_rf_window_is_preserved(self):
        result = self.planner.plan_segments(
            self.make_session()
        )

        for segment in result["segments"]:
            self.assertEqual(
                segment["center_frequency_hz"],
                145_000_000,
            )
            self.assertEqual(
                segment["bandwidth_hz"],
                2_000_000,
            )

    def test_transmitter_metadata_is_preserved(self):
        result = self.planner.plan_segments(
            self.make_session()
        )

        first_task = result["segments"][0]["tasks"][0]

        self.assertEqual(
            first_task["transmitters"][0]["tracking_status"],
            "tracked",
        )

        self.assertEqual(
            first_task["transmitters"][0]["correction_frequency_hz"],
            145_829_963.6,
        )

    def test_invalid_segment_duration_is_rejected(self):
        with self.assertRaises(ValueError):
            CaptureSegmentPlanner(segment_duration_seconds=0)

    def test_invalid_session_type_is_rejected(self):
        with self.assertRaises(TypeError):
            self.planner.plan_segments(None)

    def test_invalid_session_time_range_is_rejected(self):
        session = self.make_session()
        session["end_at"] = session["start_at"]

        with self.assertRaises(ValueError):
            self.planner.plan_segments(session)

    def test_invalid_task_time_range_is_rejected(self):
        session = self.make_session()
        session["tasks"] = [
            {
                "task_key": "invalid",
                "rise_at": "2026-12-03T10:01:00+00:00",
                "set_at": "2026-12-03T10:00:00+00:00",
            },
        ]

        with self.assertRaises(ValueError):
            self.planner.plan_segments(session)

    def test_empty_task_list_is_supported(self):
        session = self.make_session()
        session["tasks"] = []

        result = self.planner.plan_segments(session)

        self.assertEqual(result["segment_count"], 3)

        for segment in result["segments"]:
            self.assertEqual(segment["tasks"], [])

    def test_segment_transmitters_preserve_doppler_metadata(self):
        transmitter = {
            "source": "satnogs",
            "frequency_type": "exact",
            "nominal_frequency_hz": 145827000.0,
            "correction_frequency_hz": 145829963.6,
            "doppler_shift_hz": 2963.6,
            "tracking_status": "tracked",
            "doppler_timestamp": "2026-12-03T08:00:00+00:00",
        }

        task = {
            "norad_id": 26931,
            "satellite_name": "PCSAT",
            "rise_at": "2026-12-03T08:00:00+00:00",
            "set_at": "2026-12-03T08:02:00+00:00",
            "transmitters": [transmitter],
        }

        session = {
            "start_at": "2026-12-03T08:00:00+00:00",
            "end_at": "2026-12-03T08:02:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 144800000,
            "high_hz": 146800000,
            "bandwidth_hz": 2000000,
            "tasks": [task],
        }

        result = self.planner.plan_segments(session)

        for segment in result["segments"]:
            self.assertEqual(
                segment["transmitters"],
                [{
                    "norad_id": 26931,
                    "satellite_name": "PCSAT",
                    **transmitter,
                }],
            )

if __name__ == "__main__":
    unittest.main()
