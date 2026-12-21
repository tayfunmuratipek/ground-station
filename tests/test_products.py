import unittest
from pathlib import Path
from app import ssdv
from app.image_products import credible_sstv, product


class Products(unittest.TestCase):
    def test_ssdv_gaps(self):
        p = bytearray(256)
        self.assertIsNone(ssdv.packet_progress({0:p})["percent"])
        q=p.copy()
        q[11]=4
        self.assertEqual(ssdv.packet_progress({0:p,3:q}),dict(percent=50,received=2,expected=4,missing=[1,2]))
        self.assertFalse(ssdv.compatible({0:p},{1:q}))

    def test_images(self):
        from PIL import Image
        self.assertEqual(product(Path("MSU-MR-4.png"))["kind"],"infrared")
        self.assertFalse(credible_sstv(Image.new("RGB",(320,240))))
        self.assertFalse(credible_sstv(Image.effect_noise((320,240),60)))

    def test_modes(self):
        import importlib.util
        if not importlib.util.find_spec("sstv"):
            self.skipTest("SSTV not installed")
        import sstv
        from PIL import Image
        for mode in (sstv.Mode.MARTIN_1,sstv.Mode.ROBOT_36,sstv.Mode.ROBOT_72,
                     sstv.Mode.SCOTTIE_1,sstv.Mode.SCOTTIE_2,sstv.Mode.PD_120,sstv.Mode.PD_180):
            with self.subTest(mode=str(mode)):
                image=Image.linear_gradient("L").resize((mode.image_width,mode.image_height)).convert("RGB")
                decoded=list(sstv.decode(sstv.encode(image,mode),48000))
                self.assertTrue(decoded)
                self.assertEqual(decoded[0].info["sstv_mode"],mode)
                self.assertTrue(credible_sstv(decoded[0]))

    def test_ssdv_across_sessions(self):
        import shutil, subprocess, tempfile
        from PIL import Image
        if not shutil.which("ssdv"):
            self.skipTest("ssdv binary unavailable")
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            source=root/"source.jpg"
            Image.effect_noise((160,160),45).convert("RGB").save(source)
            stream=root/"stream"
            subprocess.run(["ssdv","-e","-c","TEST","-i","23",str(source),str(stream)],capture_output=True,check=True)
            data=stream.read_bytes()
            packets=[{"payload_hex":data[i:i+256].hex()} for i in range(0,len(data),256)]
            self.assertGreater(len(packets),3)
            def run(chunk,key):
                return ssdv.assemble(chunk,dict(capture_session_key=key,protocol="LORA",
                    frequency_hz=437000000,norad_id=1),"2026-01-01T00:00:00Z",root/"packets")
            self.assertFalse(run(packets[:3],"a"))
            output=run(packets[2:],"b")
            self.assertEqual(len(output),1)
            self.assertEqual(output[0]["metadata"]["ssdv_progress"]["percent"],100)
            self.assertFalse(run(packets,"c"))
