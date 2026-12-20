import unittest
from app.instrument_fields import extract


class InstrumentTests(unittest.TestCase):
    def test_science_and_housekeeping(self):
        values = dict(dsps_x_ray_sps_sun_pos_x=54, current_pate_batt=2, euv_enabled=1,
                      particle_counts_enabled=1, solar_voltage=5, solar_uv_irradiance_w_m2=2,
                      solar_xray_flux_w_m2=1e-6, plasma_temperature_k=400, ion_density_m3=100,
                      energetic_particle_counts=42)
        fields = extract(1, "gr", "fixture", values)
        self.assertEqual([x["category"] for x in fields],
                         ["solar_uv", "solar_xray", "plasma", "ionosphere", "energetic_particles"])
        self.assertTrue(all(not x["science_verified"] and x["calibrated_value"] is None for x in fields))

    def test_bad_values(self):
        values = dict(proton_counts=-1, electron_counts=True, electron_density_m3=float("nan"),
                      solar_uv_irradiance_w_m2=float("inf"), energetic_particle_counts=3.5)
        self.assertEqual(extract(1, "kaitai", "fixture", values), [])

    def test_foresail_identity(self):
        values = {"adcs.magnetometer_measurement_x": -12, "estimated_magnetometer_bias_y": 80,
                  "magnetometer_measurement_z": 33000}
        self.assertFalse(extract(1, "kaitai", "foresail1p", values))
        fields = extract(66778, "kaitai", "foresail1p", values)
        self.assertEqual(len(fields), 1)
        self.assertEqual(fields[0]["raw_value"], -12)
        self.assertIsNone(fields[0]["unit"])
