import json
import tempfile
import unittest

from pathlib import Path
from unittest.mock import Mock

from app.image_products import active_sstv


class SSTVConfigAccessTests(unittest.TestCase):

    def setUp(self):
        self.task = {
            "norad_id": 25544,
            "center_frequency_hz": 145800000,
            "rise_at": "2026-12-22T20:00:00+00:00",
            "set_at": "2026-12-22T20:10:00+00:00",
        }

    def test_inaccessible_directory(self):
        path = Mock(spec=Path)
        path.is_file.side_effect = PermissionError(
            "Directory access denied"
        )

        self.assertFalse(active_sstv(self.task, path))
        path.read_text.assert_not_called()

    def test_unreadable_event_file(self):
        path = Mock(spec=Path)
        path.is_file.return_value = True
        path.read_text.side_effect = PermissionError(
            "File access denied"
        )

        self.assertFalse(active_sstv(self.task, path))

    def test_missing_event_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing.json"
            self.assertFalse(active_sstv(self.task, path))

    def test_invalid_event_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.json"
            path.write_text("{invalid")
            self.assertFalse(active_sstv(self.task, path))

    def test_valid_active_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.json"

            path.write_text(json.dumps([{
                "norad_id": 25544,
                "frequency_hz": 145800000,
                "start": "2026-12-22T19:55:00+00:00",
                "end": "2026-12-22T20:15:00+00:00",
            }]))

            self.assertTrue(active_sstv(self.task, path))


if __name__ == "__main__":
    unittest.main()
