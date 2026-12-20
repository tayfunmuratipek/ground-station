import unittest
from unittest.mock import patch
from app.main import live_capture_source


class MeteorGain(unittest.TestCase):
    @patch('app.main.shutil.which', return_value='/usr/bin/rtl_sdr')
    def test_scoped_gain(self, _):
        args = dict(capture_mode='live', enabled=True, gain_db='auto')
        factory = live_capture_source(args)
        for norad in (57166, 59051):
            src = factory(norad_id=norad, center_frequency_hz=137506250)
            self.assertEqual(src.get_metadata()['requested_gain_db'], 28)
            self.assertIn('-g', src._command(1000))
        for norad, hz in ((41185,137800000),(57166,1700000000)):
            self.assertNotIn('-g',factory(norad_id=norad,center_frequency_hz=hz)._command(1000))
        for setting, expected in ((dict(gain_db=21),21),(dict(meteor_gain_db='auto'),None)):
            self.assertEqual(live_capture_source({**args,**setting})(
                norad_id=59051,center_frequency_hz=137506250).gain_db, expected)
