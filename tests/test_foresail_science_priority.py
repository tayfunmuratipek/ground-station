import unittest

from app.science_priority import (
    science_priority,
    protected_science_norad_ids,
)


class ForesailSciencePriorityTests(unittest.TestCase):

    def task(self, **overrides):
        task = {
            "norad_id": 66778,
            "satellite_name": "FORESAIL-1 PRIME",
            "center_frequency_hz": 437125000,
            "modes": ["9k6 MSK"],
            "mode_classification": {
                "modulations": ["MSK"],
                "protocols": [],
                "data_formats": [],
            },
        }
        task.update(overrides)
        return task

    def test_science_priority(self):
        self.assertEqual(science_priority(self.task()), 60)

    def test_wrong_frequency(self):
        self.assertEqual(
            science_priority(
                self.task(center_frequency_hz=437250000)
            ),
            30,
        )

    def test_wrong_identity(self):
        self.assertEqual(
            science_priority(self.task(norad_id=99999)),
            30,
        )

    def test_science_iq_protection(self):
        self.assertIn(66778, protected_science_norad_ids())


if __name__ == "__main__":
    unittest.main()
