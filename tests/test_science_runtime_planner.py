import unittest

from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch

from app.runtime_planner import RuntimePlanner


class ScienceRuntimePlannerTests(unittest.TestCase):

    def setUp(self):
        self.now = datetime(
            2026, 12, 20, 20, 0, 0,
            tzinfo=timezone.utc,
        )

        patcher = patch(
            "app.runtime_planner.get_active_capture_task_keys",
            return_value=set(),
        )

        patcher.start()
        self.addCleanup(patcher.stop)

    def task(
        self, nid, frequency, modes,
        rise=-10, end=300, name=None,
    ):
        return {
            "task_key": f"{nid}-{frequency}-{rise}-{end}",
            "norad_id": nid,
            "satellite_name": name or f"SAT-{nid}",
            "center_frequency_hz": frequency,
            "low_hz": frequency,
            "high_hz": frequency,
            "rise_at": (
                self.now + timedelta(seconds=rise)
            ).isoformat(),
            "set_at": (
                self.now + timedelta(seconds=end)
            ).isoformat(),
            "max_elevation_deg": 45,
            "modes": modes,
        }

    def meteor(self, **kwargs):
        return self.task(
            57166, 137900000, ["LRPT"], **kwargs
        )

    def connecta(self, **kwargs):
        return self.task(
            55012, 401525000, ["GFSK"], **kwargs
        )

    def sakhacube(self, **kwargs):
        return self.task(
            67290, 437350000, ["SSTV"], **kwargs
        )

    def orbcomm(self, **kwargs):
        return self.task(
            41189, 137250000, ["ORBCOMM"],
            name="ORBCOMM FM116", **kwargs
        )

    def ordinary(self, **kwargs):
        return self.task(
            12345, 145800000, ["FSK"], **kwargs
        )

    def plan(self, tasks, enabled=True):
        planner = RuntimePlanner(
            bandwidth_hz=2000000,
            lookahead_seconds=600,
            decoder_registry=Mock(),
            live_backlog=lambda: 0,
            science_first=enabled,
        )

        with patch(
            "app.runtime_planner.get_listening_tasks_in_window",
            return_value=tasks,
        ), patch.object(
            planner,
            "_has_compatible_decoder",
            return_value=True,
        ):
            return planner.build_plan(self.now)

    def session(self, tasks, enabled=True):
        result = self.plan(tasks, enabled)
        session = result["session"]
        self.assertIsNotNone(session)
        return session

    def ids(self, session):
        return {
            task["norad_id"]
            for task in session["tasks"]
        }

    def test_meteor_beats_all_science_targets(self):
        session = self.session([
            self.connecta(),
            self.sakhacube(),
            self.orbcomm(),
            self.meteor(),
        ])

        self.assertIn(57166, self.ids(session))
        self.assertTrue(session["continuous_lrpt"])

    def test_vhf_trial_does_not_record_without_a_decoder(self):
        planner = RuntimePlanner(
            decoder_registry=Mock(), live_backlog=lambda: 0,
            science_first=True,
        )
        pretty = self.task(58023, 137740000, ["GFSK"])
        with patch("app.runtime_planner.get_listening_tasks_in_window", return_value=[pretty]), \
             patch.object(planner, "_has_compatible_decoder", return_value=False):
            plan = planner.build_plan(self.now)
        self.assertEqual(plan["selection_policy"], "live_no_eligible_target")
        self.assertIsNone(plan["session"])
        self.assertEqual(plan["decoder_compatible_selected_count"], 0)

    def test_connecta_beats_orbcomm(self):
        session = self.session([
            self.orbcomm(),
            self.connecta(),
        ])

        self.assertIn(55012, self.ids(session))

    def test_sakhacube_beats_orbcomm(self):
        session = self.session([
            self.orbcomm(),
            self.sakhacube(),
        ])

        self.assertIn(67290, self.ids(session))

    def test_experimental_science_beats_ordinary(self):
        funcube = self.task(
            39444, 145935000, ["DBPSK"]
        )

        ordinary = self.task(
            12345, 437500000, ["FSK"]
        )

        session = self.session([ordinary, funcube])

        self.assertIn(39444, self.ids(session))

    def test_science_beats_many_orbcomm_tasks(self):
        low = [
            self.task(
                41000 + i,
                137200000 + i * 1000,
                ["ORBCOMM"],
                name=f"ORBCOMM {i}",
            )
            for i in range(40)
        ]

        session = self.session(
            low + [self.sakhacube()]
        )

        self.assertIn(67290, self.ids(session))

    def test_compatible_science_and_ordinary_share_window(self):
        ordinary = self.task(
            12345, 437500000, ["FSK"]
        )

        session = self.session([
            self.sakhacube(),
            ordinary,
        ])

        self.assertEqual(
            self.ids(session), {67290, 12345}
        )

    def test_future_meteor_reserves_receiver(self):
        session = self.session([
            self.connecta(),
            self.meteor(rise=120, end=420),
        ])

        self.assertIn(55012, self.ids(session))

        self.assertEqual(
            session["end_at"],
            (
                self.now + timedelta(seconds=60)
            ).isoformat(),
        )

    def test_unverified_uhf_science_does_not_reserve_receiver(self):
        session = self.session([
            self.orbcomm(),
            self.sakhacube(rise=120, end=420),
        ])

        self.assertIn(41189, self.ids(session))

        self.assertEqual(
            session["end_at"],
            (
                self.now + timedelta(seconds=300)
            ).isoformat(),
        )

    def test_future_science_does_not_interrupt_meteor(self):
        meteor = self.meteor()

        session = self.session([
            meteor,
            self.sakhacube(rise=120, end=420),
        ])

        self.assertIn(57166, self.ids(session))

        self.assertEqual(
            session["end_at"],
            meteor["set_at"],
        )

    def test_future_funcube_uses_science_score_without_eqsl_bonus(self):
        connecta = self.connecta()
        funcube = self.task(
            39444, 145935000, ["DBPSK"],
            rise=120, end=420,
        )

        session = self.session([connecta, funcube])

        self.assertIn(55012, self.ids(session))
        self.assertLess(session["end_at"], connecta["set_at"])

    def test_orbcomm_still_available_without_science(self):
        session = self.session([self.orbcomm()])

        self.assertIn(41189, self.ids(session))

    def test_disabled_policy_preserves_vhf_priority(self):
        session = self.session([
            self.ordinary(),
            self.connecta(),
        ], enabled=False)

        self.assertIn(12345, self.ids(session))

    def test_standard_telemetry_beats_unknown_lora(self):
        lora = self.task(
            22222, 436100000, ["LoRa"]
        )

        session = self.session([
            lora,
            self.ordinary(),
        ])

        self.assertIn(12345, self.ids(session))

    def test_iss_without_event_has_no_special_priority(self):
        iss = self.task(
            25544, 145800000, ["SSTV"]
        )

        session = self.session([
            iss,
            self.connecta(),
        ])

        self.assertIn(55012, self.ids(session))


if __name__ == "__main__":
    unittest.main()
