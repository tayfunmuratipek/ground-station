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


    def make_cw_session(self):
        session = self.make_session()

        session["tasks"] = [{
            "task_key": "origamisat-cw",
            "satellite_name": "ORIGAMISAT-2",
            "norad_id": 68795,
            "rise_at": session["start_at"],
            "set_at": session["end_at"],
            "transmitters": [{
                "frequency_type": "exact",
                "low_hz": 437505000,
                "high_hz": 437505000,
                "mode": "CW",
            }],
        }]

        session["center_frequency_hz"] = 437505000
        session["low_hz"] = 436505000
        session["high_hz"] = 438505000

        return session

    def test_legacy_cw_session_preserves_segment_layout(self):
        session = self.make_cw_session()
        session["continuous_cw"] = False

        result = self.planner.plan_segments(session)

        self.assertEqual(result["segment_count"], 3)
        self.assertEqual(
            [s["duration_seconds"] for s in result["segments"]],
            [60.0, 60.0, 10.0],
        )

    def test_legacy_balanced_cw_session_preserves_layout(self):
        session = self.make_cw_session()
        session["continuous_cw"] = False
        session["balance_live_segments"] = True

        result = self.planner.plan_segments(session)

        self.assertEqual(result["segment_count"], 3)

        for segment in result["segments"]:
            self.assertAlmostEqual(
                segment["duration_seconds"],
                130 / 3,
                places=5,
            )

    def test_persisted_continuous_cw_survives_metadata_change(self):
        session = self.make_cw_session()
        session["continuous_cw"] = True

        session["tasks"][0]["transmitters"] = []

        result = self.planner.plan_segments(session)

        self.assertEqual(result["segment_count"], 1)

    def test_detect_cw_policy_for_new_session(self):
        session = self.make_cw_session()

        self.assertTrue(
            self.planner.has_cw_transmitter(session)
        )

        session["tasks"][0]["transmitters"] = []

        self.assertFalse(
            self.planner.has_cw_transmitter(session)
        )

    def test_persisted_cw_policy_respects_duration_limit(self):
        session = self.make_cw_session()
        session["continuous_cw"] = True
        session["end_at"] = "2026-12-03T10:20:01+00:00"
        session["tasks"][0]["set_at"] = session["end_at"]

        result = self.planner.plan_segments(session)

        self.assertGreater(result["segment_count"], 1)

    def test_lrpt_policy_independent_of_cw_policy(self):
        session = self.make_cw_session()
        session["continuous_cw"] = False
        session["continuous_lrpt"] = True

        result = self.planner.plan_segments(session)

        self.assertEqual(result["segment_count"], 1)

    def test_cw_recording_is_continuous(self):
        session = self.make_cw_session()
        result = self.planner.plan_segments(session)

        self.assertEqual(result["segment_count"], 1)

        segment = result["segments"][0]

        self.assertEqual(segment["start_at"], session["start_at"])
        self.assertEqual(segment["end_at"], session["end_at"])
        self.assertEqual(segment["duration_seconds"], 130.0)

    def test_cw_recording_with_balanced_segments(self):
        session = self.make_cw_session()
        session["balance_live_segments"] = True

        result = self.planner.plan_segments(session)

        self.assertEqual(result["segment_count"], 1)
        self.assertEqual(
            result["segments"][0]["duration_seconds"],
            130.0,
        )

    def test_mixed_cw_and_gmsk_recording(self):
        session = self.make_cw_session()

        task = session["tasks"][0]
        task["norad_id"] = 68796
        task["satellite_name"] = "ARICA-2"
        task["transmitters"] = [{
            "frequency_type": "exact",
            "low_hz": 436830000,
            "high_hz": 436830000,
            "mode": "GMSK CW",
        }]

        session["center_frequency_hz"] = 436830000
        session["low_hz"] = 435830000
        session["high_hz"] = 437830000

        result = self.planner.plan_segments(session)

        self.assertEqual(result["segment_count"], 1)

    def test_cw_recording_twenty_minutes(self):
        session = self.make_cw_session()

        session["end_at"] = "2026-12-03T10:20:00+00:00"
        session["tasks"][0]["set_at"] = session["end_at"]

        result = self.planner.plan_segments(session)

        self.assertEqual(result["segment_count"], 1)
        self.assertEqual(
            result["segments"][0]["duration_seconds"],
            1200.0,
        )

    def test_cw_recording_respects_duration_limit(self):
        session = self.make_cw_session()

        session["end_at"] = "2026-12-03T10:20:01+00:00"
        session["tasks"][0]["set_at"] = session["end_at"]

        result = self.planner.plan_segments(session)

        self.assertGreater(result["segment_count"], 1)

    def test_non_cw_recording_remains_segmented(self):
        session = self.make_cw_session()

        session["tasks"][0]["transmitters"][0].update(
            mode="FSK",
            framing="AX25",
            baudrate=1200,
        )

        result = self.planner.plan_segments(session)

        self.assertEqual(result["segment_count"], 3)
        self.assertEqual(
            [s["duration_seconds"] for s in result["segments"]],
            [60.0, 60.0, 10.0],
        )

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

class HardwareCaptureLimitTests(CaptureSegmentPlannerTests):

    def long_session(self, seconds=1200):
        from datetime import timedelta

        session = self.make_cw_session()
        start = datetime.fromisoformat(session["start_at"])

        session["end_at"] = (
            start + timedelta(seconds=seconds)
        ).isoformat()

        session["tasks"][0]["set_at"] = session["end_at"]
        session["continuous_cw"] = True

        return session

    def test_hardware_capture_limits(self):
        from app.capture_segment_planner import continuous_capture_limit

        for rate, expected in (
            (240_000, 1200),
            (1_000_000, 1200),
            (2_000_000, 1073),
            (2_400_000, 894),
        ):
            with self.subTest(rate=rate):
                self.assertEqual(
                    continuous_capture_limit(rate),
                    expected,
                )

    def test_invalid_sample_rates(self):
        from app.capture_segment_planner import continuous_capture_limit

        for rate in (0, -1, True, 2_000_000.0, 2**32):
            with self.subTest(rate=rate):
                with self.assertRaises(ValueError):
                    continuous_capture_limit(rate)

    def test_long_cw_respects_hardware_limit(self):
        session = self.long_session()
        session["continuous_capture_limit_seconds"] = 1073

        segments = self.planner.plan_segments(session)["segments"]

        self.assertEqual(
            [s["duration_seconds"] for s in segments],
            [1073.0, 127.0],
        )

        self.assertEqual(
            segments[0]["end_at"],
            segments[1]["start_at"],
        )

    def test_normal_cw_remains_continuous(self):
        session = self.long_session(600)
        session["continuous_capture_limit_seconds"] = 1073

        segments = self.planner.plan_segments(session)["segments"]

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["duration_seconds"], 600)

    def test_lrpt_respects_hardware_limit(self):
        session = self.long_session()
        session["continuous_cw"] = False
        session["continuous_lrpt"] = True
        session["continuous_capture_limit_seconds"] = 894

        segments = self.planner.plan_segments(session)["segments"]

        self.assertEqual(
            [s["duration_seconds"] for s in segments],
            [894.0, 306.0],
        )

    def test_balanced_cw_respects_hardware_limit(self):
        session = self.long_session()
        session["continuous_capture_limit_seconds"] = 1073
        session["balance_live_segments"] = True

        segments = self.planner.plan_segments(session)["segments"]

        self.assertEqual(
            [s["duration_seconds"] for s in segments],
            [600.0, 600.0],
        )

    def test_legacy_long_cw_layout_unchanged(self):
        session = self.long_session()

        segments = self.planner.plan_segments(session)["segments"]

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["duration_seconds"], 1200)

    def test_non_cw_layout_unchanged(self):
        session = self.make_session()
        session["continuous_cw"] = False
        session["continuous_capture_limit_seconds"] = 1073

        segments = self.planner.plan_segments(session)["segments"]

        self.assertEqual(
            [s["duration_seconds"] for s in segments],
            [60.0, 60.0, 10.0],
        )

    def test_invalid_persisted_limits(self):
        for limit in (0, -1, 1201, True, 1073.5):
            with self.subTest(limit=limit):
                session = self.long_session()
                session["continuous_capture_limit_seconds"] = limit

                with self.assertRaises(ValueError):
                    self.planner.plan_segments(session)


if __name__ == "__main__":
    unittest.main()
