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
            self.assertEqual(len(collect(Path(d), "start", weather=True)), 2)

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
    def test_signed_offset_merge_and_fallback(self):
        import subprocess
        import time
        from app.meteor_merge import supplement_raw

        def frame(i):
            return bytes.fromhex("1acffc1d4005") + i.to_bytes(3, "big") + bytes(1015)

        for mode in ("good", "timeout", "conflict"):
            with tempfile.TemporaryDirectory() as d:
                root = Path(d)
                pool = {(frame(1)[4:6], 1): frame(1)}

                def run(cmd, **kwargs):
                    self.assertEqual(cmd[cmd.index("--freq_shift")+1], "-393750")
                    self.assertIn("cs8", cmd)
                    self.assertLessEqual(kwargs["timeout"], 150)
                    if mode == "timeout":
                        raise subprocess.TimeoutExpired(cmd, 20)
                    first = bytearray(frame(1))
                    first[55] = int(mode == "conflict")
                    (root/"direct"/"data.cadu").write_bytes(first+frame(2))

                with patch("app.meteor_merge.subprocess.run", side_effect=run):
                    supplement_raw(root/"raw.iq", root, 393750, pool, 400, time.monotonic()+80, {})
                self.assertEqual(ordered(pool,400), [frame(1),frame(2)] if mode=="good" else [frame(1)])
