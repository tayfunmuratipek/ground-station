import io
import unittest
import wave

from app.live_media import (
    LIMIT,
    CW_AUDIO_LIMIT,
    product_type,
    attachment,
)


def make_wav(
    duration,
    rate=8000,
    channels=1,
    width=2,
):
    buffer = io.BytesIO()

    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(width)
        wav.setframerate(rate)

        wav.writeframes(
            bytes(duration * rate * channels * width)
        )

    return buffer.getvalue()


class CWMediaTests(unittest.TestCase):

    def test_normal_wav_unchanged(self):
        data = make_wav(60)

        self.assertEqual(product_type(data), "wav")

        self.assertEqual(
            product_type(data, cw_audio=True),
            "wav",
        )

    def test_ten_minute_cw_wav(self):
        data = make_wav(600)

        self.assertGreater(len(data), LIMIT)

        self.assertIsNone(product_type(data))

        self.assertEqual(
            product_type(data, cw_audio=True),
            "wav",
        )

    def test_twenty_minute_cw_wav(self):
        data = make_wav(1200)

        self.assertLess(len(data), CW_AUDIO_LIMIT)

        self.assertEqual(
            product_type(data, cw_audio=True),
            "wav",
        )

    def test_duration_limit(self):
        data = make_wav(1201)

        self.assertIsNone(
            product_type(data, cw_audio=True)
        )

    def test_invalid_audio_formats(self):
        for kwargs in (
            {"rate": 16000},
            {"channels": 2},
            {"width": 1},
            {"width": 4},
        ):
            with self.subTest(kwargs=kwargs):
                data = make_wav(3, **kwargs)

                self.assertIsNone(
                    product_type(data, cw_audio=True)
                )

    def test_truncated_wav_rejected(self):
        data = make_wav(60)[:-100]

        self.assertIsNone(
            product_type(data, cw_audio=True)
        )

    def test_non_audio_rejected(self):
        self.assertIsNone(
            product_type(
                b"\x89PNG\r\n\x1a\n" + bytes(100),
                cw_audio=True,
            )
        )

    def test_conflicting_media_types_rejected(self):
        data = make_wav(60)

        self.assertIsNone(
            product_type(
                data,
                cw_audio=True,
                meteor_native=True,
            )
        )

    def test_cw_attachment(self):
        data = make_wav(600)

        media = attachment(data, cw_audio=True)

        self.assertTrue(
            media["path"].endswith(".wav")
        )

        self.assertEqual(
            media["size_bytes"], len(data)
        )

        self.assertEqual(media["label"], "Audio")

        with self.assertRaises(ValueError):
            attachment(data)


if __name__ == "__main__":
    unittest.main()
