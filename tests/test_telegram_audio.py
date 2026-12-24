import base64
import hashlib
import io
import unittest
import wave

from unittest.mock import patch

from app.telegram_notify import TelegramClient


class TelegramAudioTests(unittest.TestCase):

    def setUp(self):
        buffer = io.BytesIO()

        with wave.open(buffer, "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "NONE"))
            wav.writeframes(b"\x00\x01" * 24000)

        self.data = buffer.getvalue()
        digest = hashlib.sha256(self.data).hexdigest()

        self.message = {
            "id": "msg-123",
            "satellite": {
                "name": "ARICA-2",
                "norad_id": 68796,
            },
            "decoded_message": "AC5650DF",
            "verification": {
                "publication_status": "morse_eligible",
            },
            "media": [{
                "path": f"media/{digest}.wav",
                "size_bytes": len(self.data),
                "label": "Audio",
            }],
            "_product": base64.b64encode(self.data).decode(),
        }

        self.client = TelegramClient("test-token")

    def send(self):
        return self.client.send(
            "123",
            self.message,
            "https://example.com",
        )

    def test_morse_single_notification(self):
        with patch.object(
            self.client, "request", return_value=123
        ) as request:
            self.assertEqual(self.send(), 123)

        request.assert_called_once()

        method, fields = request.call_args.args

        self.assertEqual(method, "sendDocument")
        self.assertIn("UNVERIFIED · PARTIAL", fields["caption"])
        self.assertIn("AC5650DF", fields["caption"])

        self.assertEqual(
            request.call_args.kwargs["attachment"],
            ("document", "msg-123.wav", self.data),
        )

    def test_voice_notification(self):
        self.message["verification"]["publication_status"] = (
            "audio_eligible"
        )

        self.message["decoded_message"] = (
            "Possible voice transmission"
        )

        with patch.object(
            self.client, "request", return_value=123
        ) as request:
            self.send()

        request.assert_called_once()

        self.assertIn(
            "UNVERIFIED · AUDIO",
            request.call_args.args[1]["caption"],
        )

    def test_modified_attachment_rejected(self):
        self.message["media"][0]["size_bytes"] += 1

        with patch.object(self.client, "request") as request:
            with self.assertRaises(ValueError):
                self.send()

            request.assert_not_called()

    def test_invalid_hash_rejected(self):
        self.message["media"][0]["path"] = (
            "media/" + "0" * 64 + ".wav"
        )

        with self.assertRaises(ValueError):
            self.send()

    def test_invalid_wav_rejected(self):
        self.message["_product"] = "AAAA"

        with self.assertRaises(ValueError):
            self.send()

    def test_missing_attachment_rejected(self):
        self.message["media"] = []

        with self.assertRaises(ValueError):
            self.send()


if __name__ == "__main__":
    unittest.main()
