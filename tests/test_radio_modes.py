import unittest
import numpy as np
from app.radio_modes import cw_text, verified
from app.decoder_context import build_decoder_contexts


class RadioModes(unittest.TestCase):
    def test_select(self):
        for mode in ("CW", "LoRa", "SSTV"):
            tx = dict(norad_id=7, satellite_name="Radio", frequency_type="exact",
                      low_hz=145800000, high_hz=145800000, mode=mode)
            self.assertEqual(build_decoder_contexts({"transmitters":[tx]})[0]["protocol"], mode.upper())

    def test_crc(self):
        self.assertTrue(verified([1,2,3],(2,3)))
        self.assertFalse(verified([1,2,3],(0,3)))
        self.assertFalse(verified([1,2,3],None))

    def test_cw(self):
        signal = []
        for letter in ("...", "---", "...", "...", "---", "..."):
            for key in letter:
                signal.extend([70]*(1 if key=="." else 3))
                signal.append(0)
            signal.extend([0,0])
        raw = np.repeat(np.array(signal,dtype=np.int8),480)
        iq = np.column_stack((raw,raw))
        self.assertEqual(cw_text(iq,8000), "SOSSOS")
        self.assertEqual(cw_text(iq*0,8000), "")

    def test_fm_audio_without_sstv_dependency(self):
        import tempfile
        import wave
        from pathlib import Path
        import numpy as np
        from app.frame_tools import fm_audio

        for rate in (48000, 96000):
            with self.subTest(rate=rate):
                t = np.arange(rate // 4) / rate
                phase = 5 * np.sin(2 * np.pi * 1000 * t)

                iq = np.column_stack((
                    20000 * np.cos(phase),
                    20000 * np.sin(phase),
                )).astype("<i2")

                with tempfile.TemporaryDirectory() as root:
                    raw = Path(root) / "input.iq"
                    target = Path(root) / "output.wav"

                    iq.tofile(raw)
                    fm_audio(raw, rate, target)

                    with wave.open(str(target), "rb") as wav:
                        self.assertEqual(wav.getnchannels(), 1)
                        self.assertEqual(wav.getsampwidth(), 2)
                        self.assertEqual(wav.getframerate(), 48000)
                        self.assertEqual(wav.getnframes(), 12000)

                        pcm = np.frombuffer(
                            wav.readframes(wav.getnframes()),
                            dtype="<i2",
                        ).astype(float)

                    self.assertGreater(np.std(pcm), 1000)
                    self.assertLess(np.max(np.abs(pcm)), 32767)

                    spectrum = np.abs(np.fft.rfft(pcm))
                    frequencies = np.fft.rfftfreq(
                        len(pcm), 1 / 48000
                    )
                    peak = frequencies[np.argmax(spectrum)]

                    self.assertAlmostEqual(
                        peak, 1000, delta=4
                    )

    def test_sstv_robot36_round_trip(self):
        from app.radio_modes import available, decode
        if not available("SSTV"):
            self.skipTest("SSTV dependencies unavailable")
        import tempfile
        from pathlib import Path
        import sstv
        from PIL import Image
        mode = sstv.Mode.ROBOT_36
        audio = sstv.encode(Image.new("RGB",(mode.image_width, mode.image_height),"red"),mode)
        phase = np.cumsum(audio.astype(float)*(2*np.pi*5000/48000/32768))
        with tempfile.TemporaryDirectory() as root:
            iq = Path(root)/"input.s8"
            (100*np.stack((np.cos(phase),np.sin(phase)),axis=1)).astype(np.int8).tofile(iq)
            products = decode("SSTV",iq,48000,"2026-12-17T00:00:00+00:00",145800000)
            self.assertTrue(products)
            self.assertEqual(products[0]["message_type"],"satellite_media")
