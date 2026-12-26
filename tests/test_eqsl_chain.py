import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.radio_modes import decode


class Chain(unittest.TestCase):
    def test_selective_continuous_retry(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root) / 'samples'
            p.write_bytes(bytes(8000 * 2 * 121))
            with (patch('app.cw_deepcw.recover_deepcw', return_value=None),
                  patch('app.cw_continuous.recover_continuous', return_value=None) as cw,
                  patch('app.cw_recovery.recover') as short,
                  patch('app.radio_modes.importlib.util.find_spec', return_value=True)):
                args = ('CW', p, 8000, 'now', 437175000)
                self.assertEqual(decode(*args), [])
                cw.assert_not_called()
                self.assertEqual(decode(*args, cw_fallback=True), [])
                cw.assert_called_once()
                short.assert_not_called()
