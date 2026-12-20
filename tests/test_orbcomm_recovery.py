import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app import database
from app.orbcomm_decoder import orbit_fields
from app.orbcomm_validation import compatible, merge

GOOD = "1f1c86f09d286e75014ba6b389f4fc91371da2079109f869"
BAD = "1f2ff4cfbe1d6857e2d9722a29899c9b2bcb54089109ba6f"


def checksum(prefix):
    total = sum(prefix)
    weighted = sum((len(prefix)+2-i)*v for i, v in enumerate(prefix))
    return prefix + bytes([(total-weighted)%256, (weighted-2*total)%256])


def observation(payload=GOOD):
    return dict(decoder="orbcomm", protocol="ORBCOMM", norad_id=41183, satellite_name="FM118",
                captured_at="2026-12-18T18:57:33Z", frequency_hz=137287500,
                message_type="orbcomm_ephemeris", payload_hex=payload, metadata={})


class OrbitValidation(unittest.TestCase):
    def test_isolated_and_invalid(self):
        self.assertEqual(orbit_fields(bytes.fromhex(GOOD))["satellite_id"], "0x1C")
        self.assertIsNone(orbit_fields(bytes.fromhex(BAD)))
        self.assertIsNone(orbit_fields(bytes.fromhex(GOOD[:-2]+"00")))

    def test_week_and_longitude_wrap(self):
        a = dict(orbit_fields(bytes.fromhex(GOOD)), longitude_deg=179.99, gps_seconds_of_week=604799)
        b = dict(a, longitude_deg=-179.99, gps_week=a["gps_week"]+1, gps_seconds_of_week=0)
        self.assertTrue(compatible(a, b))
        self.assertFalse(compatible(a, dict(b, longitude_deg=10)))
        self.assertTrue(compatible(a, dict(b, gps_seconds_of_week=9000, longitude_deg=10)))

    def test_merge_and_conflict(self):
        profiles = [("base", [observation()]), ("zero", [observation(GOOD.upper())])]
        self.assertEqual(merge(profiles, {})[0]["metadata"]["profiles"], ["base", "zero"])
        changed = bytearray.fromhex(GOOD)
        changed[2] ^= 1
        other = checksum(changed[:-2]).hex()
        self.assertTrue(orbit_fields(bytes.fromhex(other)))
        self.assertEqual(merge(profiles+[("window", [observation(other)])], {}), [])

    def test_atomic_import(self):
        with tempfile.TemporaryDirectory() as d, patch.object(database, "DATABASE_PATH", Path(d)/"db"):
            database.initialize_database()
            with ThreadPoolExecutor(4) as pool:
                ids = list(pool.map(lambda i: database.save_message(dict(
                    observation(), dedupe_key=str(i), decoder_version=str(i))), range(8)))
            self.assertEqual(len(set(ids)), 1)
            self.assertEqual(len(database.get_messages()), 1)
            self.assertEqual(database.save_message(observation(GOOD.upper())), ids[0])
            with self.assertRaises(ValueError):
                database.save_message(observation(BAD))


class Radio(unittest.TestCase):
    def test_one_side_and_streaming(self):
        import numpy as np
        from app.orbcomm_recovery import ComplexNotch
        for hz in (-2050, 2050):
            tone = np.exp(2j*np.pi*hz*np.arange(48000)/48000)
            for width in (60, 120, 240):
                baseline = ComplexNotch(hz, width, 48000).apply(tone)
                self.assertLess(abs(baseline[-1]), 1e-6)
                f = ComplexNotch(hz, width, 48000)
                self.assertTrue(np.allclose(baseline, np.r_[f.apply(tone[:450]), f.apply(tone[450:])]))
                self.assertGreater(abs(ComplexNotch(hz, width, 48000).apply(tone.conj())[-1]), .99)

    def test_persistent_only(self):
        import numpy as np
        from app.orbcomm_recovery import detect
        rng = np.random.default_rng(42)
        noise = rng.normal(size=96000)+1j*rng.normal(size=96000)
        self.assertEqual(detect(noise, 48000), [])
        broad = np.repeat(noise[::10], 10)
        self.assertEqual(detect(broad, 48000), [])
        tone = np.exp(-2j*np.pi*2300*np.arange(len(noise))/48000)
        self.assertEqual(detect(noise+tone*(np.arange(len(noise))<20000), 48000), [])
        peaks = detect(noise+tone, 48000)
        self.assertEqual(len(peaks), 1)
        self.assertAlmostEqual(peaks[0], -2300, delta=6)

    def test_doppler_and_stationary(self):
        import numpy as np
        from app.orbcomm_recovery import alternatives
        t = np.arange(96000)/48000
        x = np.exp(2j*np.pi*(100*t+10*t*t))
        with patch("app.orbcomm_recovery.detect", return_value=[-3000]):
            modes = list(alternatives(x, 48000, [[0,100],[2,140]]))
        self.assertIs(modes[0][1], x)
        self.assertLess(np.std(modes[2][1][4000:]), .005)


class Recovery(unittest.TestCase):
    def test_windows(self):
        from app.orbcomm_recovery import windows
        self.assertEqual(list(windows(245,10,10)), [(0,100),(50,150),(100,200),(145,245)])
        self.assertEqual(list(windows(400,10,20)), [(0,200),(100,300),(200,400)])
        self.assertEqual(list(windows(200,10,20)), [])

    def test_worker_deadline(self):
        from app.orbcomm_recovery import recover
        counts = {}
        self.assertEqual(recover(b"00", {}, .001, counts), [])
        self.assertTrue(counts["recovery_timeout"])

    def test_legacy_job_baseline_survives_timeout(self):
        from app.orbcomm_decoder import register_orbcomm_decoder
        from app.decoder_registry import DecoderRegistry
        from subprocess import TimeoutExpired
        registry = DecoderRegistry()
        register_orbcomm_decoder(registry, doppler_at=lambda *a: {"doppler_shift_hz": 0})
        definition = registry.get("orbcomm")
        self.assertEqual(definition.metadata["version"], "1")
        ctx = dict(norad_id=41183, frequency_hz=137287500,
                   iq_recording=dict(file_size_bytes=96000, metadata=dict(
                       started_at="2026-12-18T18:57:33Z", center_frequency_hz=137287500,
                       sample_format="ci8_interleaved", sample_rate_hz=48000)))
        with patch("app.orbcomm_decoder.orbit_messages", return_value=[observation()]), \
                patch("subprocess.run", side_effect=TimeoutExpired("worker", 1, output=b'[0')):
            rows = definition.decoder([bytes(96000)], ctx)
        self.assertEqual(rows[0]["payload_hex"], GOOD)
        self.assertEqual(ctx["_frame_counts"]["recovery_timeout"], 1)

    def test_real_worker_sync_and_timestamp(self):
        from app.orbcomm_recovery import recover
        from datetime import datetime
        import numpy as np
        sync = checksum(bytes([0x65,0,0,0x1C])+bytes(6))
        bits = np.unpackbits(np.frombuffer(sync*3+bytes.fromhex(GOOD)+sync*3, np.uint8), bitorder="little")
        symbols = np.exp(1j*np.pi/2*np.cumsum(np.r_[0,np.where(bits,1,-1)]))
        raw = np.repeat(symbols, 50).astype(np.complex64)
        raw = np.round(raw.view(np.float32)*60).astype(np.int8).tobytes()
        start = "2026-12-18T18:57:33+00:00"
        counts = {}
        profiles = recover(raw, dict(rate=240000, offset=0, factor=5, started=start,
                                     track=[[0,0],[1,0]], limit=1), 15, counts)
        row = profiles[0][1][0]
        self.assertEqual(row["payload_hex"], GOOD)
        self.assertAlmostEqual((row["captured_at"]-datetime.fromisoformat(start)).total_seconds(),
                               3*96/4800, delta=.001)
