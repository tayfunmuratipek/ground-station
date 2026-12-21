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
