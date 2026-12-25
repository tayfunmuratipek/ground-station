"""Regression tests for adaptive CW orchestration."""

import unittest
from unittest.mock import patch

import numpy as np

from app.cw_adaptive_v2 import (
    correct_carrier,
    candidates_agree,
    recover_adaptive,
)


def candidate(text="ABCDE"):
    return {
        "text": text,
        "characters": [
            {
                "character": character,
                "morse": ".-",
                "start": float(index),
                "end": float(index) + 0.5,
                "boundary": False,
            }
            for index, character in enumerate(text)
        ],
        "score": 0.95,
        "verified": False,
    }


class AdaptiveCWTests(unittest.TestCase):

    def test_continuous_phase_across_blocks(self):
        rate = 8000
        duration = 25

        t = np.arange(rate * duration) / rate

        iq = np.exp(
            2j * np.pi * (1100 * t + 2 * t ** 2)
        ).astype(np.complex64)

        corrected = correct_carrier(
            iq,
            rate,
            np.array([0.0, duration]),
            np.array([1100.0, 1200.0]),
        )

        np.testing.assert_allclose(
            corrected,
            1.0,
            atol=1e-5,
        )

    def test_matching_candidates(self):
        self.assertTrue(candidates_agree({
            "V5": candidate(),
            "V6": candidate(),
        }))

    def test_text_disagreement(self):
        self.assertFalse(candidates_agree({
            "V5": candidate("ABCDE"),
            "V6": candidate("ABCDF"),
        }))

    def test_unknown_character(self):
        self.assertFalse(candidates_agree({
            "V5": candidate("AB?DE"),
            "V6": candidate("AB?DE"),
        }))

    def test_missing_decoder(self):
        self.assertFalse(candidates_agree({
            "V5": candidate(),
            "V6": None,
        }))

    def test_timing_disagreement(self):
        second = candidate()

        second["characters"][2]["start"] += 0.4

        self.assertFalse(candidates_agree({
            "V5": candidate(),
            "V6": second,
        }))

    def test_boundary_character(self):
        second = candidate()

        second["characters"][0]["boundary"] = True

        self.assertFalse(candidates_agree({
            "V5": candidate(),
            "V6": second,
        }))

    def test_silence(self):
        self.assertIsNone(
            recover_adaptive(
                np.zeros(80000, dtype=np.complex64),
                8000,
            )
        )

    def test_linear_agreement_skips_refinement(self):
        iq = np.ones(80000, dtype=np.complex64)

        track = {
            "offset_hz": 0.0,
            "drift_hz_s": 0.0,
        }

        with (
            patch(
                "app.cw_adaptive_v2.observe_residual_carrier",
                return_value=(np.arange(50), np.zeros(50)),
            ),
            patch(
                "app.cw_adaptive_v2.estimate_residual_track",
                return_value=track,
            ),
            patch(
                "app.cw_adaptive_v2.decode_variant",
                return_value={
                    "V5": candidate(),
                    "V6": candidate(),
                },
            ),
            patch(
                "app.cw_adaptive_v2.refine_residual_track"
            ) as refine,
        ):
            result = recover_adaptive(iq, 8000)

        refine.assert_not_called()

        self.assertTrue(result["decoder_agreement"])
        self.assertFalse(result["verified"])
        self.assertEqual(
            result["selected"]["method"],
            "linear",
        )


if __name__ == "__main__":
    unittest.main()
