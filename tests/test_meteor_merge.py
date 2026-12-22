import base64
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image

from app.meteor_merge import ingest, ordered
from app.public_export import public_telemetry
from app.live_media import dark_weather_image, collect
from app.special_decoders import Meteor


def png(value, highlight=False):
    im = Image.new("L", (112, 8), value)
    if highlight:
        im.paste(95, (0, 0, 16, 8))
    f = io.BytesIO()
    im.save(f, "PNG")
    return f.getvalue()


class TestMeteorMerge(unittest.TestCase):
    def test_dark(self):
        for value in (0, 12, 18):
            data = png(value)
            self.assertTrue(dark_weather_image(data))
            row = dict(decoder="satdump", protocol="LRPT",
                       metadata=json.dumps(dict(satellite_media=base64.b64encode(data).decode())))
            self.assertIsNone(public_telemetry(row))
        self.assertFalse(dark_weather_image(png(12, True)))

    def test_collection(self):
        with tempfile.TemporaryDirectory() as d:
            for i, data in enumerate([png(0), png(12), png(10, True), png(100)]):
                (Path(d)/f"{i}.png").write_bytes(data)
            im = Image.new("L", (1568, 8), 70)
            im.paste(130, (0,0,100,8))
            im.save(Path(d)/"map.png")
            im.save(Path(d)/"MSU-MR-2.png")
            im.convert("RGBA").save(Path(d)/"MSU-MR-3.png")
            sub = Path(d)/"projection"
            sub.mkdir()
            im.save(sub/"MSU-MR-1.png")
            Image.new("L", im.size, 120).save(Path(d)/"MSU-MR-4.png")
            only, = collect(Path(d), "start", weather=True)
            meta = only["metadata"]
            self.assertEqual(meta["image_product"]["channel"], 2)
            def exported():
                return public_telemetry(dict(decoder="satdump", protocol="LRPT", metadata=json.dumps(meta)))
            self.assertIsNone(exported())
            meta["vcid5_blocks"] = 1
            self.assertIsNotNone(exported())
            meta["image_product"]["kind"] = "projected"
            self.assertIsNone(exported())
            del meta["image_product"]
            meta.update(lrpt_strip=dict(channel=2,width=112),satellite_media=base64.b64encode(png(12, True)).decode())
            self.assertIsNotNone(exported())

    def test_conflict_and_wrap(self):
        def frame(k,v=0):
            return bytes.fromhex("1acffc1d4005")+k.to_bytes(3,"big")+bytes([v])*1015
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"test.cadu"
            p.write_bytes(frame(0)+frame(0xffffff)+frame(1)+frame(1,1)+frame(1)+bytes(1024)+frame(3)[:60])
            pool = {}
            self.assertEqual(ingest(pool,p),3)
            self.assertEqual(ordered(pool,5),[frame(0xffffff),frame(0)])
            pool[(b"other",5)] = frame(5)
            self.assertEqual(ordered(pool,5),[])

    def test_fallback(self):
        ctx = dict(protocol="LRPT",frequency_hz=137900000,iq_recording=dict(metadata=dict(
            started_at="2026-12-20T02:58:27+00:00",norad_id=59051,sample_format="ci8_interleaved",
            sample_rate_hz=2000000,center_frequency_hz=137506250)))
        chunks = iter([b'abc'])
        with patch("app.meteor_merge.attempt",side_effect=OSError("test")), patch(
                "app.special_decoders.ChannelDecoder.decode",return_value=["tracked"]) as fallback:
            self.assertEqual(Meteor().decode(chunks,ctx),["tracked"])
            fallback.assert_called_once_with(chunks,ctx)
            self.assertEqual(next(chunks),b'abc')


class DirectTrial(unittest.TestCase):

    @staticmethod
    def frame(i, value=0):
        return (
            bytes.fromhex("1acffc1d4005")
            + i.to_bytes(3, "big")
            + bytes([value]) * 1015
        )

    def test_signed_offset_merge_and_fallback(self):
        import subprocess
        import time
        from app.meteor_merge import supplement_raw

        frame = self.frame

        for mode in ("good", "timeout", "conflict"):
            with self.subTest(mode=mode):
                with tempfile.TemporaryDirectory() as d:
                    root = Path(d)
                    pool = {(frame(1)[4:6], 1): frame(1)}
                    order = []

                    def run(cmd, **kwargs):
                        self.assertEqual(
                            cmd[cmd.index("--freq_shift")+1],
                            "-393750",
                        )

                        self.assertIn("cs8", cmd)
                        self.assertGreater(kwargs["timeout"], 0)
                        self.assertLessEqual(kwargs["timeout"], 600)

                        pll = float(cmd[cmd.index("--pll_bw")+1])
                        order.append(pll)

                        if mode == "timeout":
                            raise subprocess.TimeoutExpired(cmd, 20)

                        first = bytearray(frame(1))
                        first[55] = int(mode == "conflict")

                        out = Path(cmd[4])
                        (out / "data.cadu").write_bytes(
                            first + frame(2)
                        )

                    counts = {}

                    with patch(
                        "app.meteor_merge.subprocess.run",
                        side_effect=run,
                    ):
                        supplement_raw(
                            root / "raw.iq",
                            root, 393750, pool, 400,
                            time.monotonic()+80,
                            counts,
                        )

                    self.assertEqual(
                        order, [0.002, 0.0015, 0.001, 0.003]
                    )

                    expected = (
                        [frame(1), frame(2)]
                        if mode == "good"
                        else [frame(1)]
                    )

                    self.assertEqual(
                        ordered(pool, 400), expected
                    )

                    if mode == "timeout":
                        self.assertEqual(
                            counts["lrpt_trial_errors"], 4
                        )

    def test_four_pll_trials_merge_unique_frames(self):
        import time
        from app.meteor_merge import supplement_raw

        frame = self.frame

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            pool = {}
            counts = {}
            calls = []

            def run(cmd, **kwargs):
                pll = float(cmd[cmd.index("--pll_bw")+1])
                calls.append(pll)

                out = Path(cmd[4])

                (out / "data.cadu").write_bytes(
                    frame(1) + frame(len(calls)+1)
                )

            with patch(
                "app.meteor_merge.subprocess.run",
                side_effect=run,
            ):
                supplement_raw(
                    root / "raw.iq",
                    root, 393750, pool, 400,
                    time.monotonic()+720,
                    counts,
                )

            self.assertEqual(
                calls, [0.002, 0.0015, 0.001, 0.003]
            )

            self.assertEqual(
                ordered(pool, 400),
                [frame(i) for i in range(1, 6)],
            )

            self.assertEqual(counts["cadu_direct"], 2)
            self.assertEqual(counts["direct_added"], 2)

            self.assertEqual(
                counts["direct_pll_0.0015_added"], 1
            )
            self.assertEqual(
                counts["direct_pll_0.001_added"], 1
            )
            self.assertEqual(
                counts["direct_pll_0.003_added"], 1
            )

    def test_four_pll_trials_receive_full_600_second_timeout(self):
        import subprocess
        from app.meteor_merge import supplement_raw

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            pool = {}
            counts = {}
            calls = []
            clock = [100.0]

            def run(cmd, **kwargs):
                timeout = kwargs["timeout"]
                calls.append((
                    float(cmd[cmd.index("--pll_bw")+1]),
                    timeout,
                ))
                clock[0] += timeout
                raise subprocess.TimeoutExpired(cmd, timeout)

            with patch(
                "app.meteor_merge.time.monotonic",
                side_effect=lambda: clock[0],
            ), patch(
                "app.meteor_merge.subprocess.run",
                side_effect=run,
            ):
                supplement_raw(
                    root / "raw.iq",
                    root, 393750, pool, 400,
                    2600.0, counts,
                )

            self.assertEqual(calls, [
                (0.002, 600),
                (0.0015, 600),
                (0.001, 600),
                (0.003, 600),
            ])
            self.assertEqual(counts["lrpt_trial_errors"], 4)
            self.assertEqual(clock[0], 2500.0)
            self.assertEqual(pool, {})

    def test_expired_budget_prevents_trials(self):
        import time
        from app.meteor_merge import supplement_raw

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            counts = {}

            with patch(
                "app.meteor_merge.subprocess.run"
            ) as run:
                supplement_raw(
                    root / "raw.iq",
                    root, 393750, {}, 400,
                    time.monotonic()+10,
                    counts,
                )

                run.assert_not_called()

            self.assertEqual(
                counts["lrpt_budget_reached"], 1
            )

    def test_budget_exhausted_after_first_trial(self):
        from app.meteor_merge import supplement_raw

        frame = self.frame

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            pool = {}
            counts = {}

            def run(cmd, **kwargs):
                (Path(cmd[4]) / "data.cadu").write_bytes(
                    frame(1) + frame(2)
                )

            with patch(
                "app.meteor_merge.time.monotonic",
                side_effect=[100, 800],
            ), patch(
                "app.meteor_merge.subprocess.run",
                side_effect=run,
            ) as mocked:

                supplement_raw(
                    root / "raw.iq",
                    root, 393750, pool, 400,
                    820, counts,
                )

            mocked.assert_called_once()

            self.assertEqual(
                ordered(pool, 400),
                [frame(1), frame(2)],
            )

            self.assertEqual(
                counts["lrpt_budget_reached"], 1
            )


class MeteorQuality(unittest.TestCase):
    def test_trial_sequence_and_weak_signal(self):
        from app.meteor_merge import run_trials
        import time
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            order = []
            def run(source, out, timeout, alpha):
                order.append(alpha)
                out.mkdir()
                if len(order) == 5:
                    (out/'valid.cadu').write_bytes(bytes.fromhex('1acffc1d4005') + bytes(1018))
            counts = {}
            with patch('app.meteor_merge.shift') as shift, patch(
                    'app.meteor_merge.invoke', side_effect=run), patch(
                    'app.meteor_merge.detect', return_value=[30570]):
                run_trials(None, None, root, {}, 400, time.monotonic()+60, counts,
                           lambda: order.append('direct'))
            self.assertEqual(order, [.7,'direct',.9,.7,.7,.7,.7,.7])
            self.assertEqual(shift.call_count, 6)
            self.assertEqual(counts['plain_1500_7'], 1)
            self.assertEqual(counts['notch_tones'], 1)

    def test_conflict_keeps_verified_baseline(self):
        from app.meteor_merge import add_trial
        frame = bytes.fromhex('1acffc1d4005') + bytes(1018)
        pool = {(frame[4:6],0):frame}
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'data.cadu'
            p.write_bytes(frame[:10]+b'x'+frame[11:]+frame[:8]+b'\1'+frame[9:])
            self.assertEqual(add_trial(pool,[p],400),0)
            self.assertEqual(ordered(pool,400),[frame])

    def test_full_rows(self):
        from app.meteor_merge import full_rows
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'MSU-MR-2.png'
            im = Image.new("L",(1568,40),120)
            im.paste(0,(112,8,224,16))
            im.save(path)
            self.assertEqual(full_rows(path),24)

    def test_tone_rejection(self):
        import numpy as np
        from app.meteor_merge import detect, shift
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'input'
            out = Path(d)/'output'
            signal = 80*np.exp(2j*np.pi*np.arange(65536)/8)
            signal.astype('F').view('f').round().astype('i1').tofile(p)
            peaks = detect(p)
            self.assertIn(31250, peaks)
            shift(p,out,0,peaks)
            result = np.fromfile(out,'F')
            self.assertLess(float(abs(result[-8192:]).mean()), .01)


class MergedFallback(unittest.TestCase):
    def test_strip_survives_but_never_displaces_native_channel(self):
        def merged(rec, raw, context, counts, provider):
            counts["merged_strip_width"] = 224
            return [strip]

        strip = {"metadata":{"lrpt_strip":{"width":224}}}
        scan = {"metadata":{"image_product":{"channel":2}}}
        for result, expected in (([], strip), ([scan], scan), (RuntimeError("test"), strip)):
            ctx = dict(protocol="LRPT",frequency_hz=137900000,iq_recording=dict(metadata=dict(
                started_at="2026-12-20T02:58:27+00:00",norad_id=59051,sample_format="ci8_interleaved",
                sample_rate_hz=2000000,center_frequency_hz=137506250)))
            with patch("app.meteor_merge.attempt",side_effect=merged), patch(
                    "app.special_decoders.ChannelDecoder.decode",side_effect=[result]):
                self.assertEqual(Meteor().decode(iter([]),ctx),[expected])
                self.assertEqual(ctx["_frame_counts"]["merged_strip_width"],224)

    def test_visible_recovery_skips_flat_tiles(self):
        from app.lrpt_strips import recover
        from tests.test_lrpt_strips import cadu, packet
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"test.cadu"
            path.write_bytes(cadu(1,0,packet(0)+packet(14)+packet(42)))
            visible = [bytes(range(112))]*8
            blank = [bytes(112)]*8
            with patch("app.lrpt_strips.decode_scan",side_effect=[blank,blank,visible]):
                msg = recover(path,"start",visible_only=True)
                self.assertEqual(msg["metadata"]["lrpt_strip"]["width"],112)
