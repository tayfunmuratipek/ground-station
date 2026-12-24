import json
import unittest
from unittest.mock import patch, Mock

from app import system_health as health


class SystemHealthTests(unittest.TestCase):

    @patch.object(health.time, "sleep")
    @patch.object(health, "cpu_times",
                  side_effect=[(1000, 700), (1100, 740)])
    def test_cpu_usage(self, times, sleep):
        self.assertEqual(health.cpu_usage(), 60.0)

    @patch.object(health, "cpu_times", return_value=None)
    def test_cpu_unavailable(self, times):
        self.assertIsNone(health.cpu_usage())

    @patch.object(health, "safe_read",
                  return_value="cpu 100 20 30 400 50 6 7 8 9 10")
    def test_cpu_counters(self, read):
        self.assertEqual(health.cpu_times(), (621, 450))

    @patch.object(health, "safe_read",
                  return_value="MemTotal: 8000 kB\nMemAvailable: 3000 kB")
    def test_memory(self, read):
        result = health.memory()
        self.assertEqual(result["percent"], 62.5)
        self.assertEqual(result["used_bytes"], 5000*1024)
        self.assertEqual(result["available_bytes"], 3000*1024)

    @patch.object(health, "safe_read", return_value="MemTotal: 8000 kB")
    def test_memory_missing_available(self, read):
        self.assertIsNone(health.memory())

    @patch.object(health, "safe_read", return_value="52400")
    def test_temperature(self, read):
        self.assertEqual(health.temperature(), 52.4)

    @patch.object(health, "safe_read", return_value="invalid")
    def test_temperature_invalid(self, read):
        self.assertIsNone(health.temperature())

    @patch.object(health, "safe_read", return_value="123456.78 200.00")
    def test_uptime(self, read):
        self.assertEqual(health.uptime(), 123456)

    @patch.object(health.shutil, "which", return_value=None)
    def test_power_unavailable(self, which):
        self.assertIsNone(health.power_status())

    @patch.object(health.shutil, "which", return_value="/usr/bin/vcgencmd")
    @patch.object(health.subprocess, "run",
                  return_value=Mock(stdout="throttled=0x50005"))
    def test_power_flags(self, run, which):
        result = health.power_status()
        self.assertTrue(result["undervoltage"])
        self.assertTrue(result["throttled"])
        self.assertTrue(result["historical_undervoltage"])
        self.assertTrue(result["historical_throttling"])

    @patch.object(health, "safe_read",
                  return_value="/dev/sda1 /mnt/private-disk ext4 rw 0 0")
    @patch.object(health.os, "stat",
                  side_effect=[Mock(st_dev=1), Mock(st_dev=1), Mock(st_dev=2)])
    @patch.object(health.shutil, "disk_usage",
                  return_value=Mock(total=1000, used=400, free=600))
    def test_storage_deduplication_and_redaction(self, usage, stat, read):
        result = health.storage()
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["percent"], 40.0)
        self.assertEqual(result[1]["available_bytes"], 600)
        self.assertNotIn("private-disk", json.dumps(result))
        self.assertNotIn("/dev/sda1", json.dumps(result))

    @patch.object(health, "safe_read", return_value=None)
    @patch.object(health.shutil, "which", return_value=None)
    def test_missing_linux_metrics(self, which, read):
        result = health.snapshot()
        for key in ("cpu_percent", "cpu_temperature_c",
                    "memory", "uptime_seconds", "power"):
            self.assertIsNone(result[key])
        json.dumps(result, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
