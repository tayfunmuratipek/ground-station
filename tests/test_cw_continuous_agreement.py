import unittest

from app.cw_continuous import (
    select_continuous_candidate,
)


def candidate(
    text="JS1YRU ORIGAMI2 81 80",
    bandwidth=100,
    threshold=3.0,
    start=10.0,
    end=50.0,
    pulses=80,
):
    return {
        "text": text,
        "morse": text,
        "bandwidth_hz": bandwidth,
        "threshold": threshold,
        "start_seconds": start,
        "end_seconds": end,
        "pulse_count": pulses,
        "wpm": 16.0,
        "timing": 0.95,
        "validity": 1.0,
        "score": 0.95,
    }


class ContinuousCWAgreementTests(unittest.TestCase):

    def test_three_matching_parameter_variants(self):
        results = [
            candidate(bandwidth=70),
            candidate(bandwidth=100),
            candidate(bandwidth=150),
        ]

        best = select_continuous_candidate(results)

        self.assertEqual(best["support_count"], 3)
        self.assertEqual(best["parameter_variants"], 3)
        self.assertTrue(best["agreement_sufficient"])

    def test_duplicate_parameters_do_not_increase_support(self):
        results = [candidate() for _ in range(9)]

        best = select_continuous_candidate(results)

        self.assertEqual(best["support_count"], 1)
        self.assertFalse(best["agreement_sufficient"])

    def test_common_substring_is_not_agreement(self):
        results = [
            candidate(bandwidth=70),
            candidate(
                text="JS1YRU ORIGAMI2",
                bandwidth=100,
                pulses=60,
            ),
            candidate(
                text="JS1YRU ORIGAMI2",
                bandwidth=150,
                pulses=60,
            ),
        ]

        best = select_continuous_candidate(results)

        self.assertEqual(
            best["text"],
            "JS1YRU ORIGAMI2 81 80",
        )

        self.assertEqual(best["support_count"], 1)
        self.assertFalse(best["agreement_sufficient"])

    def test_different_recording_positions_do_not_agree(self):
        results = [
            candidate(bandwidth=70),
            candidate(
                bandwidth=100,
                start=110,
                end=150,
            ),
            candidate(
                bandwidth=150,
                start=210,
                end=250,
            ),
        ]

        best = select_continuous_candidate(results)

        self.assertEqual(best["support_count"], 1)
        self.assertFalse(best["agreement_sufficient"])

    def test_unknown_characters_preserved(self):
        results = [
            candidate(
                text="JS1YRU ORIGAMI2 8? 80",
                bandwidth=bandwidth,
            )
            for bandwidth in (70, 100, 150)
        ]

        best = select_continuous_candidate(results)

        self.assertIn("?", best["text"])
        self.assertEqual(best["support_count"], 3)
        self.assertFalse(best["agreement_sufficient"])

    def test_empty_candidates(self):
        self.assertIsNone(
            select_continuous_candidate([])
        )


if __name__ == "__main__":
    unittest.main()
