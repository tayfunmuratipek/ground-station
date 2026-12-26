import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.radio_modes import decode


class Chain(unittest.TestCase):
    def test_continuous_retry(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root) / 'samples'
            p.write_bytes(bytes(8000 * 2 * 121))
            with (patch('app.cw_continuous.recover_continuous', return_value=None) as cw,
                  patch('app.cw_recovery.recover') as short,
                  patch('app.radio_modes.importlib.util.find_spec', return_value=True),
                  patch('app.cw_deepcw.recover_deepcw') as deep):
                args = ('CW', p, 8000, 'now', 437175000)
                import numpy as np
                for empty in (None, ({"text": " "}, None)):
                    deep.return_value = empty
                    self.assertEqual(decode(*args), [])
                    cw.assert_called_once()
                    cw.reset_mock()
                deep.return_value = ({"text": "CQ TEST"}, np.ones(8000, dtype="i2"))
                self.assertEqual(decode(*args)[0]["message_content"], "CQ TEST")
                cw.assert_not_called()
                short.assert_not_called()
