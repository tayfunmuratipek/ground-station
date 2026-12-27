import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch
from app.decoder_registry import DecoderDefinition, DecoderRegistry
from app.frequency_tracker import FrequencyTracker
from app.runtime_planner import RuntimePlanner


class TestRuntimePlanner(unittest.TestCase):

    def test_wait_for_live_orbit_catalog_before_doppler(self):
        tracker = Mock(satellites={})
        planner = RuntimePlanner(frequency_tracker=FrequencyTracker(tracker),
                                 estimate_doppler_bounds=True, live_backlog=lambda: 0)
        with patch("app.runtime_planner.get_listening_tasks_in_window", return_value=[]) as tasks:
            self.assertEqual(planner.build_plan()["status"], "awaiting_catalog")
            tasks.assert_not_called()
            tracker.satellites = {57166: object()}
            self.assertNotEqual(planner.build_plan()["status"], "awaiting_catalog")
            tasks.assert_called_once()

    def setUp(self):
        self.now = datetime(
            2026, 11, 30, 12, 0, 0,
            tzinfo=timezone.utc,
        )

        self.active_task_keys_patcher = patch(
            "app.runtime_planner.get_active_capture_task_keys",
            return_value=set(),
        )
        self.mock_active_task_keys = (
            self.active_task_keys_patcher.start()
        )
        self.addCleanup(
            self.active_task_keys_patcher.stop
        )

    def make_task(self, norad_id, frequency, rise, set_offset):
        return {
            "task_key": f"task-{norad_id}-{rise}-{set_offset}",
            "norad_id": norad_id,
            "satellite_name": f"SAT-{norad_id}",
            "rise_at": (
                self.now + timedelta(seconds=rise)
            ).isoformat(),
            "set_at": (
                self.now + timedelta(seconds=set_offset)
            ).isoformat(),
            "low_hz": frequency,
            "high_hz": frequency,
            "center_frequency_hz": frequency,
            "max_elevation_deg": 45,
            "modes": ["GMSK"],
        }

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_future_live_reservation_groups_nearby_frequencies(self, get_tasks):
        a = self.make_task(39765, 435465000, 60, 240)
        b = self.make_task(39765, 435565000, 60, 240)
        b["task_key"] = "second-frequency"
        get_tasks.return_value = [a, b]
        planner = RuntimePlanner(bandwidth_hz=240000, decoder_registry=Mock(),
                                 live_backlog=lambda: 0)
        with patch.object(planner, "_has_compatible_decoder", return_value=True):
            session = planner.build_plan(self.now)["session"]
        self.assertEqual(session["task_count"], 2)

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_in_progress_pass_only_plans_remaining_capture(self, get_tasks):
        from app.capture_executor import CaptureExecutor
        from app.capture_segment_planner import CaptureSegmentPlanner

        task = self.make_task(41557, 436445000, -125, 35)
        get_tasks.return_value = [task]
        planner = RuntimePlanner()
        session = planner.build_plan(now=self.now)["session"]
        later = planner.build_plan(now=self.now + timedelta(seconds=1))["session"]
        segments = CaptureSegmentPlanner().plan_segments(session)["segments"]
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["duration_seconds"], 35)
        self.assertEqual(session["tasks"][0]["rise_at"], task["rise_at"])
        self.assertEqual(CaptureExecutor._create_session_key(session),
                         CaptureExecutor._create_session_key(later))

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_prefers_decoder_window_over_stronger_unsupported_window(self, get_tasks):
        unsupported = [
            self.make_task(norad_id, frequency, 0, 300)
            for norad_id, frequency in enumerate((121_100_000, 121_275_000, 121_750_000), 10001)
        ]
        for task in unsupported:
            task["transmitters"] = [{
                "frequency_type": "exact",
                "low_hz": task["low_hz"],
                "high_hz": task["high_hz"],
                "mode": "FM",
            }]

        compatible = self.make_task(25544, 145_825_000, 0, 300)
        compatible["transmitters"] = [{
            "frequency_type": "exact", "low_hz": 145_825_000, "high_hz": 145_825_000,
            "modulation": "AFSK", "framing": "AX.25",
        }]
        get_tasks.return_value = [*unsupported, compatible]
        registry = DecoderRegistry()
        registry.register(DecoderDefinition(
            name="test-profile", description="ISS fixture", decoder=Mock(),
            available=True, fallback=True, supported_norad_ids={25544},
        ))

        old_plan = RuntimePlanner().build_plan(now=self.now)
        new_plan = RuntimePlanner(decoder_registry=registry).build_plan(now=self.now)

        self.assertEqual(old_plan["session"]["task_count"], 3)
        self.assertEqual(new_plan["selection_policy"], "decoder_preferred")
        self.assertEqual(new_plan["decoder_compatible_candidate_count"], 1)
        self.assertEqual(new_plan["decoder_compatible_selected_count"], 1)
        self.assertEqual([task["norad_id"] for task in new_plan["session"]["tasks"]], [25544])

        # An empty registry retains normal RF selection and explains the fallback.
        fallback = RuntimePlanner(decoder_registry=DecoderRegistry()).build_plan(now=self.now)
        self.assertEqual(fallback["selection_policy"], "rf_fallback")
        self.assertEqual(fallback["decoder_compatible_selected_count"], 0)
        self.assertEqual(fallback["session"], old_plan["session"])

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_builds_session_for_sequential_tasks(self, mock_get_tasks):
        tasks = [
            self.make_task(10001, 145_800_000, 0, 300),
            self.make_task(10002, 145_900_000, 360, 660),
        ]
        mock_get_tasks.return_value = tasks

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=600,
        )

        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["candidate_count"], 2)

        session = result["session"]

        self.assertEqual(session["task_count"], 2)
        self.assertEqual(session["satellite_count"], 2)
        self.assertEqual(session["start_at"], tasks[0]["rise_at"])
        self.assertEqual(session["end_at"], tasks[1]["set_at"])
        self.assertEqual(len(session["tasks"]), 2)

        self.assertEqual(
            [task["task_key"] for task in session["tasks"]],
            [task["task_key"] for task in tasks],
        )

        self.assertEqual(
            session["tasks"][0]["low_hz"],
            tasks[0]["low_hz"],
        )

        self.assertEqual(
            session["tasks"][0]["high_hz"],
            tasks[0]["high_hz"],
        )

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_preserves_transmitters_in_session(self, mock_get_tasks):
        transmitters = [
            {
                "source": "SatNOGS",
                "description": "Telemetry transmitter",
                "modulation": "GMSK",
                "baudrate": 9600,
                "framing": "AX.25",
                "transmitter_name": "TX-1",
            }
        ]

        task = self.make_task(10003, 145_800_000, 0, 300)
        task["transmitters"] = transmitters
        mock_get_tasks.return_value = [task]

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=600,
        )

        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "planned")
        self.assertEqual(
            result["session"]["tasks"][0]["transmitters"],
            transmitters,
        )

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_applies_frequency_tracking_to_selected_tasks(
        self,
        mock_get_tasks,
    ):
        task = self.make_task(10004, 145_800_000, 0, 300)

        task["transmitters"] = [{
            "source": "gr-satellites",
            "low_hz": 145_800_000,
            "high_hz": 145_800_000,
            "frequency_type": "exact",
        }]

        mock_get_tasks.return_value = [task]

        frequency_tracker = Mock()

        tracked_task = dict(task)
        tracked_task["transmitters"] = [{
            **task["transmitters"][0],
            "tracking_status": "tracked",
            "nominal_frequency_hz": 145_800_000.0,
            "correction_frequency_hz": 145_799_900.0,
        }]

        frequency_tracker.track_tasks.return_value = [
            tracked_task
        ]

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=600,
            frequency_tracker=frequency_tracker,
        )

        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "planned")

        frequency_tracker.track_tasks.assert_called_once_with(
            [task],
            at_time=self.now,
        )

        transmitter = (
            result["session"]["tasks"][0]["transmitters"][0]
        )

        self.assertEqual(
            transmitter["tracking_status"],
            "tracked",
        )
        self.assertEqual(
            transmitter["nominal_frequency_hz"],
            145_800_000.0,
        )
        self.assertEqual(
            transmitter["correction_frequency_hz"],
            145_799_900.0,
        )

        planned_task = result["session"]["tasks"][0]

        self.assertEqual(
            planned_task["nominal_frequency_hz"],
            145_800_000,
        )
        self.assertEqual(
            planned_task["tuning_frequency_hz"],
            145_800_000,
        )
        self.assertEqual(
            planned_task["transmitters"][0]["tuning_frequency_hz"],
            145_799_900.0,
        )

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_doppler_bounds_affect_grouping_before_selection(self, mock_get_tasks):
        exact = self.make_task(10004, 145_800_000, 60, 300)
        exact["transmitters"] = [{
            "frequency_type": "exact",
            "low_hz": 145_800_000,
            "high_hz": 145_800_000,
        }]
        band = self.make_task(10005, 145_800_090, 60, 300)
        band["transmitters"] = [{"frequency_type": "range"}]
        mock_get_tasks.return_value = [exact, band]
        satellite_tracker = Mock()

        def doppler(norad_id, transmit_frequency_hz, at_time):
            self.assertEqual(norad_id, 10004)
            offset = -20 if at_time == self.now + timedelta(seconds=180) else 0
            return {
                "doppler_shift_hz": offset,
                "observed_frequency_hz": transmit_frequency_hz + offset,
                "correction_frequency_hz": transmit_frequency_hz + offset,
                "radial_velocity_m_s": 0,
                "timestamp": at_time.isoformat(),
            }

        satellite_tracker.get_doppler.side_effect = doppler
        planner = RuntimePlanner(
            bandwidth_hz=100,
            frequency_tracker=FrequencyTracker(satellite_tracker),
            estimate_doppler_bounds=True,
        )
        self.assertEqual(
            planner.build_plan(now=self.now)["session"]["task_count"], 1,
        )
        self.assertEqual(
            [call.kwargs["at_time"] for call in satellite_tracker.get_doppler.call_args_list[:3]],
            [self.now + timedelta(seconds=offset) for offset in (60, 180, 300)],
        )
        self.assertEqual(exact["low_hz"], 145_800_000)

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_nusat_window_must_fit_complete_passband_and_sampled_shift(self, get_tasks):
        carrier = 436_445_000
        task = self.make_task(41557, carrier, 0, 300)
        task["transmitters"] = [{
            "frequency_type": "exact",
            "low_hz": carrier,
            "high_hz": carrier,
        }]
        get_tasks.return_value = [task]
        satellite_tracker = Mock()

        def doppler(norad_id, transmit_frequency_hz, at_time):
            shift = 2_000 if at_time == self.now + timedelta(seconds=150) else 0
            return {
                "doppler_shift_hz": shift,
                "observed_frequency_hz": transmit_frequency_hz + shift,
                "correction_frequency_hz": transmit_frequency_hz + shift,
                "radial_velocity_m_s": 0,
                "timestamp": at_time.isoformat(),
            }

        satellite_tracker.get_doppler.side_effect = doppler
        tracker = FrequencyTracker(satellite_tracker)
        narrow = RuntimePlanner(
            bandwidth_hz=173_999, frequency_tracker=tracker, estimate_doppler_bounds=True,
        )
        self.assertEqual(narrow.build_plan(now=self.now)["status"], "no_candidate")

        exact = RuntimePlanner(
            bandwidth_hz=174_000, frequency_tracker=tracker, estimate_doppler_bounds=True,
        )
        session = exact.build_plan(now=self.now)["session"]
        self.assertEqual(session["low_hz"], carrier - 86_000)
        self.assertEqual(session["high_hz"], carrier + 88_000)
        self.assertEqual(session["tasks"][0]["nominal_frequency_hz"], carrier)

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_preserves_untrackable_frequency_metadata(
        self,
        mock_get_tasks,
    ):
        task = self.make_task(10005, 145_800_000, 0, 300)

        task["transmitters"] = [{
            "source": "satnogs",
            "low_hz": 145_800_000,
            "high_hz": 145_900_000,
            "frequency_type": "range",
        }]

        mock_get_tasks.return_value = [task]

        frequency_tracker = Mock()

        tracked_task = dict(task)
        tracked_task["transmitters"] = [{
            **task["transmitters"][0],
            "tracking_status": "not_trackable",
            "tracking_reason": (
                "Frequency record is not an exact carrier."
            ),
            "correction_frequency_hz": None,
        }]

        frequency_tracker.track_tasks.return_value = [
            tracked_task
        ]

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=600,
            frequency_tracker=frequency_tracker,
        )

        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "planned")

        transmitter = (
            result["session"]["tasks"][0]["transmitters"][0]
        )

        self.assertEqual(transmitter["frequency_type"], "range")
        self.assertEqual(transmitter["low_hz"], 145_800_000)
        self.assertEqual(transmitter["high_hz"], 145_900_000)
        self.assertEqual(
            transmitter["tracking_status"],
            "not_trackable",
        )
        self.assertIsNone(
            transmitter["correction_frequency_hz"]
        )

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_excludes_tasks_reserved_by_active_sessions(
        self,
        mock_get_tasks,
    ):
        reserved_task = self.make_task(
            10006, 145_800_000, 0, 300
        )
        available_task = self.make_task(
            10007, 145_900_000, 360, 660
        )

        mock_get_tasks.return_value = [
            reserved_task,
            available_task,
        ]

        self.mock_active_task_keys.return_value = {
            reserved_task["task_key"]
        }

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=600,
        )

        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(
            result["available_candidate_count"],
            1,
        )
        self.assertEqual(
            [
                task["task_key"]
                for task in result["session"]["tasks"]
            ],
            [available_task["task_key"]],
        )

        self.mock_active_task_keys.assert_called_once_with(
            now=self.now,
        )

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_returns_no_candidate_when_all_tasks_are_reserved(
        self,
        mock_get_tasks,
    ):
        tasks = [
            self.make_task(10008, 145_800_000, 0, 300),
            self.make_task(10009, 145_900_000, 360, 660),
        ]

        mock_get_tasks.return_value = tasks

        self.mock_active_task_keys.return_value = {
            task["task_key"] for task in tasks
        }

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=600,
        )

        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "no_candidate")
        self.assertIsNone(result["session"])
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(
            result["available_candidate_count"],
            0,
        )

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_returns_no_candidate_for_empty_database_result(
        self,
        mock_get_tasks,
    ):
        mock_get_tasks.return_value = []

        planner = RuntimePlanner()
        result = planner.build_plan(now=self.now)

        self.assertEqual(result["status"], "no_candidate")
        self.assertIsNone(result["session"])
        self.assertEqual(result["candidate_count"], 0)



    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_live_bands_during_backlog(self, get_tasks):
        from app.orbcomm_decoder import register_orbcomm_decoder
        registry = DecoderRegistry()
        register_orbcomm_decoder(registry, doppler_at=Mock())
        registry.register(DecoderDefinition(name="uhf", decoder=Mock(), available=True,
            fallback=True, supported_norad_ids={40012}))
        def task(n, f, rise):
            t = self.make_task(n, f, rise, 250)
            t["transmitters"] = [dict(frequency_type="exact", low_hz=f, high_hz=f,
                                     modulation="FSK", framing="AX.25", baudrate=9600)]
            return t
        uhf = task(40012, 437421000, -10)
        vhf = task(41189, 137800000, -10)
        for count in (0, 12, 18, 24, 100):
            for deadline in (-1, 3600):
                p = RuntimePlanner(bandwidth_hz=240000, decoder_registry=registry,
                    uhf_until=self.now+timedelta(seconds=deadline), live_backlog=lambda: count)
                for tasks, target in (([uhf], 40012), ([vhf], 41189), ([uhf, vhf], 41189),
                                      ([uhf, task(41189, 137800000, 30)], 40012)):
                    get_tasks.return_value = tasks
                    self.assertEqual(p.build_plan(self.now)["session"]["tasks"][0]["norad_id"], target)
                get_tasks.return_value = [task(40012, 401000000, 0)]
                session = p.build_plan(self.now)["session"]
                self.assertIsNotNone(session)
                self.assertEqual(session["tasks"][0]["norad_id"], 40012)
                self.assertEqual(session["tasks"][0]["frequency_hz"], 401000000)

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_long_live_window_is_fixed_and_preserves_task(self, get_tasks):
        from app.pass_window import live_window
        p = RuntimePlanner(live_backlog=lambda:0, decoder_registry=Mock())
        long = self.make_task(14129,145810000,-18000,1800)
        normal = self.make_task(57166,137900000,0,1200)
        self.assertEqual(live_window(normal),normal)
        get_tasks.return_value = [long]
        with patch.object(p,"_has_compatible_decoder",return_value=True):
            self.assertIsNone(p.build_plan(self.now)["session"])
            for elapsed in (1200,1350):
                session = p.build_plan(self.now+timedelta(seconds=elapsed))["session"]
                self.assertEqual(session["duration_seconds"],1800-elapsed)
                self.assertEqual(session["tasks"][0]["rise_at"],long["rise_at"])
                self.assertEqual(session["end_at"],long["set_at"])
        self.assertEqual(live_window(long)["rise_at"],(self.now+timedelta(seconds=1200)).isoformat())



    def test_decode_waits_for_orbits(self):
        from app.decode_retry_executor import DecodeRetryExecutor
        worker = DecodeRetryExecutor(Mock(), ready=lambda: False, live_priority=True)
        with patch("app.database.get_retryable_decode_jobs") as fetch:
            self.assertEqual(worker.execute_once()["selected"], 0)
            fetch.assert_not_called()

    def test_timeout_does_not_repeat_same_iq(self):
        from app.gr_satellites_decoder import GrSatellitesTimeout
        from app.decoder_pipeline import DecoderPipeline
        pipeline = Mock()
        definition = Mock()
        definition.decoder.side_effect = GrSatellitesTimeout("timeout")
        from threading import Lock
        pipeline._decoder_lock = Lock()
        with patch("app.database.finish_decode_job", return_value=True) as finish:
            result = DecoderPipeline._decode_recording_with_definition(
                pipeline, {"iq_file_path":"sample.iq", "file_size_bytes":16000,
                           "metadata":{"sample_format":"ci8_interleaved","sample_rate_hz":8000}},
                {"protocol":"AX25"}, definition,
                decode_job_id=1, attempt_count=1)
            self.assertEqual(result["status"], "failed")
            definition.decoder.assert_called_once()
            self.assertFalse(finish.call_args.kwargs["retryable"])

    def test_overnight_channel_profiles(self):
        from app.signal_profiles import channel_profile
        for n, f, protocol, modulation, baud in (
            (22825,436795000,"AX25","AFSK",1240), (56749,435450000,"AX100","MSK",None),
            (43804,437775000,"AX100","MSK",None), (43768,436600000,"AX100","FSK",None),
        ):
            profile = channel_profile(dict(norad_id=n, frequency_hz=f, protocol=protocol,
                                           modulation=modulation, symbol_rate=baud))
            self.assertLessEqual(profile[1], 96000)



    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_meteor_beats_active_connecta_and_vhf(self, get_tasks):
        meteor = self.make_task(57166, 137900000, -10, 300)
        vhf = self.make_task(41189, 145800000, -10, 300)
        connecta = self.make_task(55012, 401525000, -10, 300)

        get_tasks.return_value = [connecta, vhf, meteor]

        planner = RuntimePlanner(
            bandwidth_hz=240000,
            decoder_registry=Mock(),
            live_backlog=lambda: 0,
        )

        with patch.object(
            planner, "_has_compatible_decoder", return_value=True
        ):
            session = planner.build_plan(self.now)["session"]

        self.assertIsNotNone(session)
        self.assertEqual(session["tasks"][0]["norad_id"], 57166)
        self.assertTrue(session["continuous_lrpt"])

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_meteor_capture_center_keeps_selected_lrpt_channel_in_band(self, get_tasks):
        for rate, frequency, expected_center in (
            (1_024_000, 137_900_000, 137_650_000),
            (1_024_000, 137_100_000, 137_506_250),
            (2_000_000, 137_100_000, 137_650_000),
        ):
            with self.subTest(rate=rate, frequency=frequency):
                task = self.make_task(59051, frequency, -10, 300)
                get_tasks.return_value = [task]
                planner = RuntimePlanner(
                    bandwidth_hz=rate, decoder_registry=Mock(), live_backlog=lambda: 0,
                )
                with patch.object(planner, "_has_compatible_decoder", return_value=True):
                    session = planner.build_plan(self.now)["session"]
                self.assertEqual(session["center_frequency_hz"], expected_center)
                self.assertEqual(session["low_hz"], expected_center - rate / 2)
                self.assertEqual(session["high_hz"], expected_center + rate / 2)
                self.assertTrue(session["continuous_lrpt"])

    @patch.dict("os.environ", {}, clear=True)
    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_default_live_meteor_plan_uses_only_137900(self, get_tasks):
        planner = RuntimePlanner(decoder_registry=Mock(), live_backlog=lambda: 0)
        for norad in (57166, 59051):
            with self.subTest(norad=norad):
                primary = self.make_task(norad, 137_900_000, -10, 300)
                backup = self.make_task(norad, 137_100_000, -20, 300)
                primary["transmitters"] = [{
                    "frequency_type": "exact",
                    "low_hz": 137_900_000,
                    "high_hz": 137_900_000,
                    "mode": "LRPT",
                }]
                backup["transmitters"] = [
                    dict(primary["transmitters"][0], low_hz=137_100_000, high_hz=137_100_000),
                ]
                get_tasks.return_value = [backup, primary]
                session = planner.build_plan(self.now)["session"]
                self.assertEqual(session["center_frequency_hz"], 137_650_000)
                self.assertEqual([task["task_key"] for task in session["tasks"]], [primary["task_key"]])

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_vhf_beats_active_connecta(self, get_tasks):
        vhf = self.make_task(41189, 145800000, -10, 300)
        connecta = self.make_task(55012, 401525000, -10, 300)

        get_tasks.return_value = [connecta, vhf]

        planner = RuntimePlanner(
            bandwidth_hz=240000,
            decoder_registry=Mock(),
            live_backlog=lambda: 0,
        )

        with patch.object(
            planner, "_has_compatible_decoder", return_value=True
        ):
            session = planner.build_plan(self.now)["session"]

        self.assertIsNotNone(session)
        self.assertEqual(session["tasks"][0]["norad_id"], 41189)

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_future_connecta_does_not_interrupt_meteor(self, get_tasks):
        meteor = self.make_task(57166, 137900000, -10, 300)
        connecta = self.make_task(55012, 401525000, 120, 420)

        get_tasks.return_value = [meteor, connecta]

        planner = RuntimePlanner(
            bandwidth_hz=240000,
            decoder_registry=Mock(),
            live_backlog=lambda: 0,
        )

        with patch.object(
            planner, "_has_compatible_decoder", return_value=True
        ):
            session = planner.build_plan(self.now)["session"]

        self.assertIsNotNone(session)
        self.assertEqual(session["tasks"][0]["norad_id"], 57166)
        self.assertEqual(session["end_at"], meteor["set_at"])
        self.assertTrue(session["continuous_lrpt"])

    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_future_meteor_reserves_receiver_before_rise(self, get_tasks):
        connecta = self.make_task(55012, 401525000, -10, 300)
        meteor = self.make_task(57166, 137900000, 120, 420)

        get_tasks.return_value = [connecta, meteor]

        planner = RuntimePlanner(
            bandwidth_hz=240000,
            decoder_registry=Mock(),
            live_backlog=lambda: 0,
        )

        with patch.object(
            planner, "_has_compatible_decoder", return_value=True
        ):
            session = planner.build_plan(self.now)["session"]

        self.assertIsNotNone(session)
        self.assertEqual(session["tasks"][0]["norad_id"], 55012)
        self.assertEqual(
            session["end_at"],
            (self.now + timedelta(seconds=60)).isoformat()
        )


if __name__ == "__main__":
    unittest.main()
