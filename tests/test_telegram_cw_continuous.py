import base64
import hashlib
import io
import unittest
import wave

from unittest.mock import patch

from app.telegram_notify import (
    TelegramClient,
    meaningful_notification,
)


class ContinuousCWTelegramTests(unittest.TestCase):

    def setUp(self):
        self.client = TelegramClient("test-token")

    def make_message(self, duration=600, rate=8000):
        buffer = io.BytesIO()

        with wave.open(buffer, "wb") as wav:
            wav.setparams((1, 2, rate, 0, "NONE", "NONE"))
            wav.writeframes(b"\x00\x01" * (duration * rate))

        data = buffer.getvalue()
        digest = hashlib.sha256(data).hexdigest()

        message = {
            "id": "msg-123",
            "satellite": {
                "name": "ORIGAMISAT-2",
                "norad_id": 68795,
            },
            "decoder_name": "cw",
            "protocol": "CW",
            "audio_classification": "morse_candidate",
            "decoded_message": (
                "JS1YRU ORIGAMI2 81 80 7A 33 " * 100
            ).strip(),
            "verification": {
                "publication_status": "morse_eligible",
                "review_status": "unverified",
            },
            "media": [{
                "path": f"media/{digest}.wav",
                "size_bytes": len(data),
                "label": "Audio",
            }],
            "_product": base64.b64encode(data).decode(),
        }

        return message, data

    def send(self, message):
        return self.client.send(
            "123",
            message,
            "https://example.com",
        )

    def assert_rejected(self, message):
        with patch.object(self.client, "request") as request:
            with self.assertRaises(ValueError):
                self.send(message)

            request.assert_not_called()

    def test_long_cw_single_notification(self):
        message, data = self.make_message()

        self.assertGreater(len(data), 4 * 1024**2)
        self.assertTrue(meaningful_notification(message))

        with patch.object(
            self.client, "request", return_value=123
        ) as request:
            self.assertEqual(self.send(message), 123)

        request.assert_called_once()

        method, fields = request.call_args.args

        self.assertEqual(method, "sendDocument")
        self.assertLessEqual(len(fields["caption"]), 1000)
        self.assertIn("UNVERIFIED", fields["caption"])

        self.assertEqual(
            request.call_args.kwargs["attachment"],
            ("document", "msg-123.wav", data),
        )

    def test_twenty_minute_recording(self):
        message, data = self.make_message(1200)

        with patch.object(
            self.client, "request", return_value=123
        ) as request:
            self.assertEqual(self.send(message), 123)

        request.assert_called_once()

        self.assertEqual(
            request.call_args.kwargs["attachment"][2],
            data,
        )

    def test_duration_limit(self):
        message, _ = self.make_message(1201)
        self.assert_rejected(message)

    def test_other_audio_limit_unchanged(self):
        message, _ = self.make_message()

        message.update(
            decoder_name="audio",
            protocol="AUDIO",
            audio_classification="speech_candidate",
        )

        message["verification"]["publication_status"] = (
            "audio_eligible"
        )

        self.assert_rejected(message)

    def test_wrong_protocol_rejected(self):
        message, _ = self.make_message()
        message["protocol"] = "AUDIO"
        self.assert_rejected(message)

    def test_wrong_classification_rejected(self):
        message, _ = self.make_message()
        message["audio_classification"] = "speech_candidate"
        self.assert_rejected(message)

    def test_wrong_sample_rate_rejected(self):
        message, _ = self.make_message(600, rate=16000)
        self.assert_rejected(message)

    def test_modified_hash_rejected(self):
        message, _ = self.make_message()

        message["media"][0]["path"] = (
            "media/" + "0" * 64 + ".wav"
        )

        self.assert_rejected(message)

    def test_modified_size_rejected(self):
        message, _ = self.make_message()
        message["media"][0]["size_bytes"] += 1
        self.assert_rejected(message)

    def test_technical_only_notification_rejected(self):
        message, _ = self.make_message(3)

        message["verification"]["publication_status"] = (
            "technical_only"
        )

        self.assertFalse(meaningful_notification(message))


if __name__ == "__main__":
    unittest.main()
