import base64
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.lrpt_strips import recover, narrow


def cadu(counter, pointer, payload):
    return (bytes.fromhex('1acffc1d4005') + counter.to_bytes(3,'big') + bytes(3)
            + pointer.to_bytes(2,'big') + payload.ljust(882,b'\0') + bytes(128))


def packet(x,apid=65):
    # Fourteen zero DC deltas + EOB, standard grayscale Huffman tables.
    stream = bytes.fromhex('28a28a')*3 + bytes.fromhex('28af')
    body = bytes(8)+bytes([x])+bytes.fromhex('0000fff062')+stream
    return bytes([8,apid,0,1])+(len(body)-1).to_bytes(2,'big')+body


class StripTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'test.cadu'

    def test_partial_and_continuation(self):
        from PIL import Image
        pkt=packet(0)+packet(14)
        self.path.write_bytes(cadu(1,826,bytes(826)+pkt[:56])+cadu(2,len(pkt)-56,pkt[56:]))
        img=recover(self.path,'start')
        meta=img['metadata']
        self.assertEqual(meta['lrpt_strip']['width'],224)
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(meta['satellite_media']))).size,(224,8))
        self.path.write_bytes(cadu(1,826,bytes(826)+pkt[:56])+cadu(3,len(pkt)-56,pkt[56:]))
        self.assertEqual(recover(self.path,'start')['metadata']['lrpt_strip']['width'],160)

    def test_reject_noise_and_separate_bands(self):
        for buf in (bytes(1024),cadu(1,0,packet(0,70)),cadu(1,0,packet(0))[:900]):
            self.path.write_bytes(buf)
            self.assertIsNone(recover(self.path,'start'))
        self.path.write_bytes(cadu(1,0,packet(0)+packet(14,67)+packet(28)))
        self.assertEqual(recover(self.path,'start')['metadata']['lrpt_strip']['width'],112)

    def test_filter_no_shift_or_length_change(self):
        import numpy as np
        samples=np.zeros((262150,2),dtype=np.int8)
        samples[262143,0]=100
        self.path.write_bytes(samples.tobytes())
        target=self.path.with_suffix('.s8')
        narrow(self.path,target,240000)
        out=np.fromfile(target,dtype=np.int8).reshape(-1,2)
        self.assertEqual(out.shape,samples.shape)
        self.assertEqual(out[:,0].argmax(),262143)

    def test_no_loss_if_extra_trial_fails(self):
        from app.special_decoders import Meteor
        def run(args,**kw):
            if 'filtered' in args[3]:
                raise OSError('optional trial unavailable')
            folder=Path(args[4])
            folder.mkdir()
            (folder/'image.cadu').write_bytes(cadu(1,0,packet(0)))
        self.path.write_bytes(bytes(1024))
        with patch('app.special_decoders.subprocess.run',side_effect=run), patch(
                'app.lrpt_strips.decode_scan',return_value=[bytes(range(112))]*8):
            m=Meteor().process(self.path,240000,'start',{})
        self.assertEqual(m[0]['metadata']['trial'],'standard')
