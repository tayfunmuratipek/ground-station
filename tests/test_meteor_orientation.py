"""Regression tests for automatic METEOR orientation."""

import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone

import cbor2

from app.meteor_products import orbital_direction


TLE = {
    "line1": (
        "1 59051U 24039A   26354.51821363 "
        "-.00000011  00000+0  15046-4 0  9999"
    ),
    "line2": (
        "2 59051  98.7297 311.7181 0007090 "
        "  0.0451   0.0726 14.22446659145752"
    ),
    "name": "METEOR-M2 4",
    "norad": 59051,
}


class MeteorOrientationTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write_product(self, start, tle=None, duration=330):
        timestamp = datetime.fromisoformat(
            start
        ).timestamp()

        data = {
            "instrument": "msu_mr",
            "images": [{
                "name": "1",
                "timestamps": [
                    timestamp,
                    timestamp + duration / 2,
                    timestamp + duration,
                ],
            }],
        }

        if tle is not None:
            data["tle"] = tle

        (self.root / "product.cbor").write_bytes(
            cbor2.dumps(data)
        )

    def test_ascending_real_orbit(self):
        self.write_product(
            "2026-12-21T15:30:21+00:00",
            TLE,
        )

        self.assertEqual(
            orbital_direction(self.root),
            "ascending",
        )

    def test_descending_real_orbit(self):
        from skyfield.api import (
            EarthSatellite, load, wgs84
        )
        from datetime import timedelta

        ts = load.timescale(builtin=True)

        satellite = EarthSatellite(
            TLE["line1"], TLE["line2"],
            TLE["name"], ts,
        )

        start = datetime(
            2026, 12, 21, 0, 0,
            tzinfo=timezone.utc,
        )

        found = False

        for minute in range(0, 1440, 10):
            a = start + timedelta(minutes=minute)
            b = a + timedelta(seconds=330)

            lat_a = wgs84.subpoint(
                satellite.at(ts.from_datetime(a))
            ).latitude.degrees

            lat_b = wgs84.subpoint(
                satellite.at(ts.from_datetime(b))
            ).latitude.degrees

            if 10 < lat_b < lat_a < 60:
                self.write_product(
                    a.isoformat(), TLE
                )

                self.assertEqual(
                    orbital_direction(self.root),
                    "descending",
                )

                found = True
                break

        self.assertTrue(found)

    def test_missing_tle(self):
        self.write_product(
            "2026-12-21T15:30:21+00:00"
        )

        self.assertEqual(
            orbital_direction(self.root),
            "unknown",
        )

    def test_stale_tle(self):
        self.write_product(
            "2027-01-21T15:30:21+00:00",
            TLE,
        )

        self.assertEqual(
            orbital_direction(self.root),
            "unknown",
        )

    def test_wrong_satellite(self):
        self.write_product(
            "2026-12-21T15:30:21+00:00",
            dict(TLE, norad=57166),
        )

        self.assertEqual(
            orbital_direction(self.root),
            "unknown",
        )

    def test_insufficient_duration(self):
        self.write_product(
            "2026-12-21T15:30:21+00:00",
            TLE,
            duration=1,
        )

        self.assertEqual(
            orbital_direction(self.root),
            "unknown",
        )

    def test_missing_metadata(self):
        self.assertEqual(
            orbital_direction(self.root),
            "unknown",
        )


if __name__ == "__main__":
    unittest.main()
