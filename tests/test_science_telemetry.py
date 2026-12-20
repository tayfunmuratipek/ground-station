import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from app.science_priority import load_catalog
from app.telemetry_fields import measurements
from app.frame_tools import enrich


class ScienceTelemetryTests(unittest.TestCase):

    def test_scientific_parser_mapping(self):
        expected = {
            "101098": "erminaz2",
            "101095": "erminaz2",
            "101094": "erminaz2",
            "67290": "sakhacubecholbon",
            "68796": "arica2",
        }

        catalog = load_catalog()

        for norad, parser in expected.items():
            with self.subTest(norad=norad):
                self.assertEqual(
                    catalog[norad]["kaitai_parser"],
                    parser
                )

    def test_unverified_science_payloads(self):
        catalog = load_catalog()

        for norad in (
            "101098", "101095", "101094",
            "67290", "68796"
        ):
            with self.subTest(norad=norad):
                self.assertFalse(
                    catalog[norad]["science_payload_verified"]
                )

    def test_magnetic_field(self):
        values = dict(measurements({
            "magnetic_field": {
                "x": 12.5,
                "y": -23.7,
                "z": 41.2
            }
        }))

        self.assertEqual(values["magnetic_field.x"], 12.5)
        self.assertEqual(values["magnetic_field.y"], -23.7)
        self.assertEqual(values["magnetic_field.z"], 41.2)

    def test_radiation_fields(self):
        values = dict(measurements({
            "radiation_dose_rate": 0.125,
            "radioactivity": {"counts": 1234}
        }))

        self.assertEqual(
            values["radiation_dose_rate"], 0.125
        )
        self.assertEqual(
            values["radioactivity.counts"], 1234
        )

    def test_gamma_spectrometry(self):
        values = dict(measurements({
            "gamma_spectrometry": {"counts": 512}
        }))

        self.assertEqual(
            values["gamma_spectrometry.counts"], 512
        )

    def test_angular_velocity(self):
        values = dict(measurements({
            "angular_velocity": {"x": 0.03}
        }))

        self.assertEqual(
            values["angular_velocity.x"], 0.03
        )

    def test_private_fields_excluded(self):
        values = dict(measurements({
            "radiation_password": 123,
            "gamma_secret_token": 456,
            "magnetic_field": {"x": 10}
        }))

        self.assertEqual(values, {
            "magnetic_field.x": 10
        })

    def test_nonfinite_values_excluded(self):
        values = dict(measurements({
            "radiation_dose_rate": float("nan"),
            "magnetic_field": {
                "x": float("inf"),
                "y": 12
            }
        }))

        self.assertEqual(values, {
            "magnetic_field.y": 12
        })

    def test_parser_routing(self):
        expected = {
            101098: "erminaz2",
            101095: "erminaz2",
            101094: "erminaz2",
            67290: "sakhacubecholbon",
            68796: "arica2",
        }

        for norad, parser in expected.items():
            with self.subTest(norad=norad):
                messages = [{"payload_hex": "00"}]

                with patch(
                    "app.frame_tools.Path.is_file",
                    return_value=True
                ), patch(
                    "app.frame_tools.Path.exists",
                    return_value=True
                ), patch(
                    "app.frame_tools.subprocess.run"
                ) as run:

                    run.return_value.stdout = json.dumps([
                        {"magnetic_field.x": 12.5}
                    ])
                    run.return_value.stderr = ""

                    enrich(messages, None, norad)

                    args = run.call_args.args[0]

                    self.assertEqual(
                        args[-2:], ["kaitai", parser]
                    )

                    self.assertEqual(
                        messages[0]["metadata"]["telemetry_sources"],
                        ["kaitai." + parser]
                    )

    @unittest.skipUnless(
        Path("/usr/bin/python3").is_file()
        and Path(
            "/usr/lib/python3/dist-packages/satellites/telemetry/funcube.py"
        ).is_file(),
        "System FUNcube parser unavailable"
    )
    def test_funcube_invalid_lengths(self):
        result = subprocess.run(
            [
                "/usr/bin/python3",
                "-I",
                "app/telemetry_worker.py",
                "gr",
                "funcube"
            ],
            input=json.dumps(["00", "010203", "FFFF"]),
            capture_output=True,
            text=True,
            timeout=30,
            check=True
        )

        self.assertEqual(
            json.loads(result.stdout),
            [{}, {}, {}]
        )

        self.assertIn("ValueError", result.stderr)


if __name__ == "__main__":
    unittest.main()
