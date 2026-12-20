import unittest
from datetime import datetime, timezone, timedelta

from app.rf_window_selector import RFWindowSelector


class ScienceRFWindowTests(unittest.TestCase):

    def setUp(self):
        self.now = datetime.now(timezone.utc)

    def task(self, nid, frequency, priority):
        return {
            "task_key": str(nid),
            "norad_id": nid,
            "satellite_name": str(nid),
            "center_frequency_hz": frequency,
            "low_hz": frequency - 5000,
            "high_hz": frequency + 5000,
            "rise_at": (
                self.now - timedelta(seconds=30)
            ).isoformat(),
            "set_at": (
                self.now + timedelta(seconds=300)
            ).isoformat(),
            "max_elevation_deg": 45,
            "priority": priority,
        }

    def selector(self):
        return RFWindowSelector(
            bandwidth_hz=2_000_000,
            priority_function=lambda t: t["priority"],
        )

    def test_science_beats_many_low_value_tasks(self):
        science = self.task(67290, 437350000, 80)

        low = [
            self.task(10000 + i, 137500000 + i * 1000, 10)
            for i in range(40)
        ]

        result = self.selector().select(
            low + [science], now=self.now
        )

        self.assertIn(
            67290,
            [t["norad_id"] for t in result["tasks"]]
        )

    def test_meteor_beats_science(self):
        meteor = self.task(57166, 137900000, 100)
        science = self.task(67290, 437350000, 80)

        result = self.selector().select(
            [science, meteor], now=self.now
        )

        self.assertEqual(
            result["tasks"][0]["norad_id"], 57166
        )

    def test_compatible_targets_share_window(self):
        science = self.task(67290, 437350000, 80)
        ordinary = self.task(12345, 437500000, 30)

        result = self.selector().select(
            [science, ordinary], now=self.now
        )

        self.assertEqual(result["task_count"], 2)

    def test_equal_priority_prefers_more_tasks(self):
        tasks = [
            self.task(10001, 145900000, 60),
            self.task(10002, 437100000, 60),
            self.task(10003, 437200000, 60),
        ]

        result = self.selector().select(
            tasks, now=self.now
        )

        self.assertEqual(result["task_count"], 2)

    def test_default_selector_preserves_old_behavior(self):
        science = self.task(67290, 437350000, 80)

        low = [
            self.task(10000 + i, 137500000 + i * 1000, 10)
            for i in range(10)
        ]

        result = RFWindowSelector().select(
            low + [science], now=self.now
        )

        self.assertEqual(result["task_count"], 10)

    def test_priority_does_not_override_bandwidth(self):
        science = self.task(67290, 437350000, 80)
        science["low_hz"] = 435000000
        science["high_hz"] = 440000000

        ordinary = self.task(12345, 145900000, 30)

        result = self.selector().select(
            [science, ordinary], now=self.now
        )

        self.assertEqual(
            result["tasks"][0]["norad_id"], 12345
        )


if __name__ == "__main__":
    unittest.main()
