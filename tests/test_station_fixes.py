import unittest
from datetime import datetime, timedelta, timezone
from app.visibility import visible_span, visible_tasks


class Visibility(unittest.TestCase):
    def test_meteor_requires_southern_arc_but_keeps_full_pass(self):
        from types import SimpleNamespace
        start = datetime(2026, 12, 29, tzinfo=timezone.utc)
        end = start + timedelta(seconds=100)
        task = {"norad_id": 57166, "rise_at": start.isoformat(),
                "set_at": end.isoformat()}

        class Satellite:
            def __init__(self, azimuth):
                self.azimuth = azimuth
            def __sub__(self, observer):
                return self
            def at(self, times):
                return self
            def altaz(self):
                return (SimpleNamespace(degrees=[30] * 21),
                        SimpleNamespace(degrees=[self.azimuth] * 21), None)

        tracker = SimpleNamespace(observer=object(),
                                  timescale=SimpleNamespace(from_datetimes=lambda values: values),
                                  satellites={57166: Satellite(180)})
        parse = datetime.fromisoformat
        self.assertEqual(list(visible_tasks([task], tracker, start, parse, (90, 270, 20))), [task])
        tracker.satellites[57166] = Satellite(0)
        self.assertEqual(list(visible_tasks([task], tracker, start, parse, (90, 270, 20))), [])
        tracker.satellites.clear()
        self.assertEqual(list(visible_tasks([task, task], tracker, start, parse,
                                            (90, 270, 20))), [task, task])

    def test_sky(self):
        a = datetime.now(timezone.utc)
        d = timedelta(seconds=5)
        def window(el, az, mask=(90,270,20)):
            return visible_span(a, a+4*d, el, az, mask)
        self.assertIsNone(window([15]*5, [28,25,23,20,18]))
        self.assertIsNone(window([70]*5, [10]*5))
        self.assertEqual(window([10,20,50,45,20], [100,125,150,180,285]), (a+d,a+3*d))
        self.assertEqual(window([50]*5, [180,180,0,180,180]), (a,a+d))
        self.assertEqual(window([50]*5, [355]*5, (350,10,20)), (a,a+4*d))


class LoRa(unittest.TestCase):
    def test_preambles(self):
        import numpy as np
        from app.lora_scan import candidates
        rng = np.random.default_rng(42)
        for sf in range(7,13):
            n = 2 << sf
            t = np.arange(n)/2
            chirp = np.exp(1j*np.pi*(t*t/(n/2)-t))
            x = np.roll(np.tile(chirp, 10), n//3)
            x *= np.exp(2j*np.pi*1750*np.arange(len(x))/250000)
            noise = rng.normal(size=(2,len(x)))
            noise = noise[0]+1j*noise[1]
            self.assertFalse(candidates(noise,sf))
            self.assertTrue(candidates(x+noise,sf))

    def test_empty_lora_result_skips_telemetry_and_image_processing(self):
        from app.special_decoders import RadioMode
        from unittest.mock import patch
        from pathlib import Path
        with patch("subprocess.run") as worker, patch("app.frame_tools.enrich") as enrich, \
                patch("app.ssdv.extend") as extend:
            worker.return_value.stdout = "[]"
            result = RadioMode().process(Path("iq"), 240000, "start",
                                         dict(protocol="LORA", frequency_hz=436100000))
        self.assertEqual(result, [])
        enrich.assert_not_called()
        extend.assert_not_called()

    def test_limit_no_retry(self):
        from app.special_decoders import RadioMode
        from app.lora_scan import ScanLimit
        from unittest.mock import patch
        from pathlib import Path
        import subprocess
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("test", 55)):
            with self.assertRaises(ScanLimit) as cm:
                RadioMode().process(Path("iq"), 240000, "start",
                                    dict(protocol="LORA", frequency_hz=436100000))
        self.assertFalse(cm.exception.retryable)


class Quality(unittest.TestCase):
    def test_constant_noise_burst(self):
        import numpy as np
        import tempfile
        from app.rf_quality import screen
        with tempfile.NamedTemporaryFile() as f:
            data = np.zeros((48000,2),dtype="<i2")
            data.tofile(f.name)
            self.assertEqual(screen(f.name,48000,1200), "constant")
            data[:] = np.random.default_rng(16).normal(0,20,data.shape)
            data.tofile(f.name)
            self.assertEqual(screen(f.name,48000,1200), "quiet")
            data[32000:33000,0] += (200*np.sin(np.arange(1000)*0.1)).astype(int)
            data.tofile(f.name)
            self.assertEqual(screen(f.name,48000,1200), "activity")


class MeteorPriority(unittest.TestCase):
    def test_weather_guard(self):
        from app.runtime_planner import RuntimePlanner
        from unittest.mock import Mock, patch
        import os
        now = datetime.now(timezone.utc)
        def task(n,hz,delay):
            return dict(norad_id=n,task_key=str(n),satellite_name='test',center_frequency_hz=hz,
                        low_hz=hz,high_hz=hz,modes=[],max_elevation_deg=50,
                        rise_at=(now+timedelta(seconds=delay)).isoformat(),
                        set_at=(now+timedelta(seconds=620)).isoformat(),
                        transmitters=[dict(frequency_type='exact',low_hz=hz,high_hz=hz,mode='CW')])
        tasks = [task(7,435000000,90),task(57166,137900000,100)]
        with patch.dict(os.environ,{},clear=True), patch(
            'app.runtime_planner.get_active_capture_task_keys',return_value=set()), patch(
            'app.runtime_planner.get_listening_tasks_in_window',return_value=tasks):
            planner=RuntimePlanner(live_backlog=lambda:0,decoder_registry=Mock())
            session=planner.build_plan(now)['session']
            self.assertTrue(session['continuous_lrpt'])
            self.assertEqual(session['tasks'][0]['norad_id'],57166)


class UHF(unittest.TestCase):
    def test_tone(self):
        import numpy as np
        import tempfile
        from pathlib import Path
        from scripts.check_uhf import contrast
        with tempfile.NamedTemporaryFile() as f:
            raw = np.random.default_rng(16).normal(0,5,(48000,2))
            raw.astype('i1').tofile(f.name)
            self.assertLess(abs(contrast(Path(f.name),240000,5000)[0]),1)
            raw[:,0] += 60*np.sin(np.arange(len(raw))*0.13)
            raw.astype('i1').tofile(f.name)
            self.assertGreater(contrast(Path(f.name),240000,5000)[0],10)
