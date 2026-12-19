import unittest

from app.runtime_planner import priority_rank, is_priority


class AntennaPriorityTests(unittest.TestCase):

    def task(self, norad, frequency):
        return {
            "norad_id": norad,
            "center_frequency_hz": frequency,
        }

    def test_meteor_m2_3_first_priority(self):
        self.assertEqual(
            priority_rank(self.task(57166, 137900000)), 2
        )

    def test_meteor_m2_4_first_priority(self):
        self.assertEqual(
            priority_rank(self.task(59051, 137100000)), 2
        )

    def test_vhf_second_priority(self):
        for frequency in (
            130000000,
            137100000,
            145800000,
            150000000,
        ):
            self.assertEqual(
                priority_rank(self.task(12345, frequency)), 1
            )

    def test_connecta_has_no_special_priority(self):
        connecta = self.task(55012, 401525000)
        ordinary = self.task(12345, 401525000)

        self.assertEqual(priority_rank(connecta), 0)
        self.assertEqual(
            priority_rank(connecta),
            priority_rank(ordinary)
        )
        self.assertFalse(is_priority(connecta))

    def test_uhf_normal_priority(self):
        self.assertEqual(
            priority_rank(self.task(12345, 437325000)), 0
        )

    def test_priority_order(self):
        meteor = self.task(57166, 137900000)
        vhf = self.task(12345, 145800000)
        connecta = self.task(55012, 401525000)

        self.assertGreater(
            priority_rank(meteor), priority_rank(vhf)
        )
        self.assertGreater(
            priority_rank(vhf), priority_rank(connecta)
        )

    def test_vhf_boundaries(self):
        self.assertEqual(
            priority_rank(self.task(12345, 129999999)), 0
        )
        self.assertEqual(
            priority_rank(self.task(12345, 150000001)), 0
        )

    def test_non_lrpt_meteor_is_not_first_priority(self):
        self.assertEqual(
            priority_rank(self.task(57166, 435000000)), 0
        )
