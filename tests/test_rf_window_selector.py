import unittest
from datetime import datetime, timezone, timedelta

from app.rf_window_selector import RFWindowSelector


class TestRFWindowSelector(unittest.TestCase):

    def setUp(self):
        self.now = datetime(
            2026, 11, 30, 12, 0, 0,
            tzinfo=timezone.utc,
        )
        self.selector = RFWindowSelector(
            bandwidth_hz=2_000_000,
            lookahead_seconds=60,
        )

    def make_task(
        self, norad_id, low_hz, high_hz,
        rise_offset=-10, set_offset=300, elevation=45,
    ):
        return {
            "norad_id": norad_id,
            "satellite_name": f"SAT-{norad_id}",
            "rise_at": (
                self.now + timedelta(seconds=rise_offset)
            ).isoformat(),
            "set_at": (
                self.now + timedelta(seconds=set_offset)
            ).isoformat(),
            "low_hz": low_hz,
            "high_hz": high_hz,
            "center_frequency_hz": (low_hz + high_hz) / 2,
            "max_elevation_deg": elevation,
            "modes": ["GMSK"],
        }

    def test_accepts_single_point_frequency(self):
        task = self.make_task(10001, 145_800_000, 145_800_000)
        result = self.selector.select([task], now=self.now)
        self.assertIsNotNone(result)
        self.assertEqual(result["task_count"], 1)

    def test_rf_window_is_centered_on_carrier_frequency(self):
        carrier_hz = 145_800_000

        task = self.make_task(
            10001,
            carrier_hz,
            carrier_hz,
        )

        result = self.selector.select(
            [task],
            now=self.now,
        )

        self.assertIsNotNone(result)
        self.assertEqual(
            result["center_frequency_hz"],
            carrier_hz,
        )
        self.assertEqual(
            result["low_hz"],
            carrier_hz - 1_000_000,
        )
        self.assertEqual(
            result["high_hz"],
            carrier_hz + 1_000_000,
        )

    def test_groups_frequencies_inside_same_window(self):
        tasks = [
            self.make_task(10001, 145_800_000, 145_800_000),
            self.make_task(10002, 145_900_000, 145_900_000),
        ]
        result = self.selector.select(tasks, now=self.now)
        self.assertIsNotNone(result)
        self.assertEqual(result["task_count"], 2)
        self.assertEqual(result["satellite_count"], 2)

    def test_shared_window_keeps_both_carriers_away_from_band_edges(self):
        selector = RFWindowSelector(bandwidth_hz=1_024_000)
        tasks = [
            self.make_task(101098, 435_900_000, 435_900_000),
            self.make_task(102000, 436_350_000, 436_350_000),
        ]
        result = selector.select(tasks, now=self.now)
        self.assertEqual(result["task_count"], 2)
        self.assertAlmostEqual(result["center_frequency_hz"], 436_125_000)
        self.assertGreaterEqual(435_900_000 - result["low_hz"], 287_000)

    def test_groups_carriers_that_need_a_center_between_them(self):
        tasks = [
            self.make_task(10001, 145_800_000, 145_800_000),
            self.make_task(10002, 147_600_000, 147_600_000),
        ]
        result = self.selector.select(tasks, now=self.now)
        self.assertEqual(result["task_count"], 2)
        self.assertLessEqual(result["low_hz"], 145_800_000)
        self.assertGreaterEqual(result["high_hz"], 147_600_000)

    def test_window_score_matches_exhaustive_frequency_grid(self):
        selector = RFWindowSelector(bandwidth_hz=10, lookahead_seconds=60)
        cases = [
            [(100, 100), (109, 109), (125, 125)],
            [(100, 103), (108, 110), (111, 115)],
            [(100, 110), (110, 110), (110, 120)],
        ]
        for ranges in cases:
            with self.subTest(ranges=ranges):
                tasks = [
                    self.make_task(index, low, high, elevation=15 * index)
                    for index, (low, high) in enumerate(ranges, start=1)
                ]
                expected_score = max(
                    selector._score(
                        [task for task in tasks
                         if edge <= task["low_hz"] and task["high_hz"] <= edge + 10],
                        self.now,
                    )
                    for edge in range(90, 126)
                )
                result = selector.select(tasks, now=self.now)
                self.assertEqual(result["score"], expected_score)
                self.assertEqual(result["high_hz"] - result["low_hz"], 10)

    def test_guard_reserves_space_at_both_receiver_edges(self):
        selector = RFWindowSelector(bandwidth_hz=100, guard_hz=10)
        boundary = self.make_task(10001, 145_800_000, 145_800_080)
        result = selector.select([boundary], now=self.now)
        self.assertEqual(result["low_hz"], 145_799_990)
        self.assertEqual(result["high_hz"], 145_800_090)
        self.assertEqual(result["bandwidth_hz"], 100)
        too_wide = self.make_task(10001, 145_800_000, 145_800_081)
        self.assertIsNone(selector.select([too_wide], now=self.now))

    def test_rejects_expired_task(self):
        task = self.make_task(
            10001, 145_800_000, 145_800_000,
            rise_offset=-600, set_offset=-1,
        )
        self.assertIsNone(self.selector.select([task], now=self.now))

    def test_rejects_reversed_frequency_range(self):
        task = self.make_task(10001, 145_900_000, 145_800_000)
        self.assertIsNone(self.selector.select([task], now=self.now))

    def test_rejects_frequency_range_wider_than_receiver(self):
        task = self.make_task(10001, 145_000_000, 148_000_000)
        self.assertIsNone(self.selector.select([task], now=self.now))

    def test_rejects_task_beyond_lookahead(self):
        task = self.make_task(
            10001, 145_800_000, 145_800_000,
            rise_offset=120,
        )
        self.assertIsNone(self.selector.select([task], now=self.now))

    def test_groups_sequential_tasks_in_same_rf_window(self):
        self.selector = RFWindowSelector(
            bandwidth_hz=2_000_000,
            lookahead_seconds=1200,
        )
        tasks = [
            self.make_task(
                10001, 145_800_000, 145_800_000,
                rise_offset=0, set_offset=300,
            ),
            self.make_task(
                10002, 145_900_000, 145_900_000,
                rise_offset=360, set_offset=660,
            ),
            self.make_task(
                10003, 146_100_000, 146_100_000,
                rise_offset=720, set_offset=1080,
            ),
        ]
        result = self.selector.select(tasks, now=self.now)
        self.assertIsNotNone(result)
        self.assertEqual(result["task_count"], 3)
        self.assertEqual(result["satellite_count"], 3)

    def test_session_covers_all_selected_task_intervals(self):
        self.selector = RFWindowSelector(
            bandwidth_hz=2_000_000,
            lookahead_seconds=1200,
        )
        tasks = [
            self.make_task(
                10001, 145_800_000, 145_800_000,
                rise_offset=0, set_offset=300,
            ),
            self.make_task(
                10002, 145_900_000, 145_900_000,
                rise_offset=360, set_offset=660,
            ),
        ]
        result = self.selector.select(tasks, now=self.now)
        self.assertIsNotNone(result)
        self.assertEqual(result["common_start"], tasks[0]["rise_at"])
        self.assertEqual(result["common_end"], tasks[1]["set_at"])

    def test_preserves_each_task_individual_time_window(self):
        self.selector = RFWindowSelector(
            bandwidth_hz=2_000_000,
            lookahead_seconds=1200,
        )
        tasks = [
            self.make_task(
                10001, 145_800_000, 145_800_000,
                rise_offset=0, set_offset=300,
            ),
            self.make_task(
                10002, 145_900_000, 145_900_000,
                rise_offset=360, set_offset=660,
            ),
        ]
        result = self.selector.select(tasks, now=self.now)
        self.assertIsNotNone(result)
        selected = {task["norad_id"]: task for task in result["tasks"]}
        self.assertEqual(selected[10001]["rise_at"], tasks[0]["rise_at"])
        self.assertEqual(selected[10002]["rise_at"], tasks[1]["rise_at"])


if __name__ == "__main__":
    unittest.main()
