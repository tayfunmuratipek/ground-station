import unittest

from app.science_priority import (
    science_priority,
    load_catalog,
    load_vhf_trials,
    is_vhf_trial_channel,
    protected_science_norad_ids,
)


class SciencePriorityTests(unittest.TestCase):

    def task(self, norad, frequency, modes=None, name=""):
        return {
            "norad_id": norad,
            "center_frequency_hz": frequency,
            "modes": modes or [],
            "satellite_name": name,
        }

    def test_catalog_loads(self):
        self.assertEqual(len(load_catalog()), 17)

    def test_vhf_trial_catalog_does_not_claim_verified_science(self):
        trials = load_vhf_trials()
        self.assertGreaterEqual(len(trials), 50)
        self.assertEqual(science_priority(self.task(58023, 137740000, ["GFSK"])), 25)
        self.assertEqual(science_priority(self.task(5485, 136694000, ["CW"])), 25)
        self.assertEqual(science_priority(self.task(66756, 137925000, ["LORA"])), 45)
        self.assertEqual(science_priority(self.task(41182, 137288000, ["ORBCOMM"], "ORBCOMM FM110")), 0)
        self.assertEqual(science_priority(self.task(98222, 137500000, ["UNKNOWN"])), 30)
        self.assertTrue(is_vhf_trial_channel(self.task(58023, 137740000)))
        self.assertFalse(is_vhf_trial_channel(self.task(98222, 137500000)))

    def test_vhf_science_trials_keep_iq_for_review(self):
        protected = protected_science_norad_ids()
        self.assertNotIn(11416, protected)  # NOAA 6: no supported downlink
        self.assertNotIn(5485, protected)   # SHINSEI: derelict
        self.assertNotIn(58023, protected)  # PRETTY: no validated local science
        self.assertIn(66756, protected)     # MAUVE: local CRC-valid LoRa frames
        self.assertIn(25544, protected)  # ISS: SCIENCE label from curated catalog
        self.assertIn(57166, protected)  # METEOR
        self.assertNotIn(98222, protected)

    def test_meteor_m2_3(self):
        self.assertEqual(
            science_priority(
                self.task(57166, 137900000)
            ), 100
        )

    def test_meteor_m2_4(self):
        self.assertEqual(
            science_priority(
                self.task(59051, 137100000)
            ), 100
        )

    def test_meteor_alternate_channel(self):
        self.assertEqual(
            science_priority(
                self.task(59051, 137912500)
            ), 100
        )

    def test_meteor_unrelated_frequency(self):
        self.assertEqual(
            science_priority(
                self.task(57166, 435000000)
            ), 30
        )

    def test_sakhacube_sstv(self):
        self.assertEqual(
            science_priority(
                self.task(67290, 437350000, ["SSTV"])
            ), 45
        )

    def test_sakhacube_gamma_experimental(self):
        self.assertEqual(
            science_priority(
                self.task(67290, 437350000, ["GMSK"])
            ), 45
        )

    def test_sakhacube_multiple_modes(self):
        self.assertEqual(
            science_priority(
                self.task(
                    67290, 437350000, ["GMSK", "SSTV"]
                )
            ), 45
        )

    def test_connecta(self):
        self.assertEqual(
            science_priority(
                self.task(55012, 401525000, ["GFSK"])
            ), 35
        )

    def test_funcube(self):
        self.assertEqual(
            science_priority(
                self.task(39444, 145935000, ["DBPSK"])
            ), 60
        )

    def test_erminaz(self):
        self.assertEqual(
            science_priority(
                self.task(101098, 435900000, ["FSK"])
            ), 45
        )

    def test_iss_without_event(self):
        self.assertEqual(
            science_priority(
                self.task(25544, 145800000, ["SSTV"])
            ), 30
        )

    def test_iss_with_event(self):
        self.assertEqual(
            science_priority(
                self.task(25544, 145800000, ["SSTV"]),
                event_active=True,
            ), 95
        )

    def test_orbcomm(self):
        self.assertEqual(
            science_priority(
                self.task(
                    41182, 137250000,
                    name="ORBCOMM FM110"
                )
            ), 0
        )

    def test_unknown_lora(self):
        self.assertEqual(
            science_priority(
                self.task(12345, 436100000, ["LoRa"])
            ), 5
        )

    def test_cw(self):
        self.assertEqual(
            science_priority(
                self.task(12345, 437000000, ["CW"])
            ), 1
        )

    def test_standard_telemetry(self):
        self.assertEqual(
            science_priority(
                self.task(12345, 437000000, ["FSK"])
            ), 30
        )

    def test_frequency_mismatch(self):
        self.assertEqual(
            science_priority(
                self.task(67290, 435000000, ["SSTV"])
            ), 30
        )

    def test_mode_mismatch(self):
        self.assertEqual(
            science_priority(
                self.task(67290, 437350000, ["CW"])
            ), 1
        )

    def test_disabled_channel(self):
        self.assertEqual(
            science_priority(
                self.task(39430, 437250000, ["FSK"])
            ), 30
        )

    def test_json_modes(self):
        self.assertEqual(
            science_priority(
                self.task(
                    67290, 437350000, '["SSTV"]'
                )
            ), 45
        )

    def test_invalid_task(self):
        self.assertEqual(
            science_priority(
                {"norad_id": "invalid"}
            ), 30
        )


    def test_real_erminaz_classification(self):
        task = self.task(
            101098, 435900000,
            ["FSK / 9600 baud / CCSDS Reed-Solomon"]
        )
        task["mode_classification"] = {
            "modulations": ["FSK"],
            "symbol_rates_baud": [9600],
        }
        self.assertEqual(science_priority(task), 45)

    def test_real_hades_classification(self):
        task = self.task(
            68446, 436875000,
            ["200/800*/1600_FSK SSDV"]
        )
        task["mode_classification"] = {
            "modulations": ["FSK"],
            "data_formats": ["SSDV"],
        }
        self.assertEqual(science_priority(task), 45)

    def test_json_mode_classification(self):
        task = self.task(
            101094, 145960000,
            ["FSK / 9600 baud / CCSDS Reed-Solomon"]
        )
        task["mode_classification"] = (
            '{"modulations": ["FSK"]}'
        )
        self.assertEqual(science_priority(task), 30)

    def test_arica_cw_only(self):
        self.assertEqual(
            science_priority(
                self.task(68796, 436830000, ["CW"])
            ), 1
        )

    def test_arica_digital(self):
        task = self.task(
            68796, 436830000, ["4k8_GMSK CW"]
        )
        task["mode_classification"] = {
            "modulations": ["GMSK", "CW"]
        }
        self.assertEqual(science_priority(task), 45)

    def test_invalid_mode_classification(self):
        task = self.task(
            12345, 437000000, ["FSK"]
        )
        task["mode_classification"] = "invalid"
        self.assertEqual(science_priority(task), 30)

    def test_sakhacube_decoder_fsk(self):
        task = self.task(
            67290, 437350000,
            ["FSK / 9600 baud / USP"]
        )
        task["mode_classification"] = {
            "modulations": ["FSK"]
        }
        self.assertEqual(science_priority(task), 45)


if __name__ == "__main__":
    unittest.main()
