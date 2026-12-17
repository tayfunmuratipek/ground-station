import unittest
from datetime import datetime, timedelta, timezone
from app.visibility import visible_span


class Visibility(unittest.TestCase):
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
