import tempfile
import unittest

from pathlib import Path

from app.iq_window_decoder import decode_windows


class IQWindowDecoderTests(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

        self.path = (
            Path(self.directory.name) / "capture.iq"
        )

        self.original = bytes(
            index % 256 for index in range(2600)
        )

        self.path.write_bytes(self.original)

        self.recording = {
            "iq_file_path": str(self.path),
            "file_size_bytes": len(self.original),
            "sha256": "original-checksum",
            "metadata": {
                "sample_format": "ci8_interleaved",
                "sample_rate_hz": 10,
                "started_at": "2026-12-25T16:00:00+00:00",
                "center_frequency_hz": 437505000,
            },
        }

        self.context = {
            "protocol": "AX25",
            "iq_recording": self.recording,
        }

    def test_long_recording_processed_in_windows(self):
        received = []
        starts = []

        def decoder(chunks, context):
            received.append(b"".join(chunks))

            starts.append(
                context["iq_recording"]["metadata"]["started_at"]
            )

            return {
                "payload_hex": "ABCD",
                "message_type": "kiss_frame",
            }

        messages = decode_windows(
            decoder,
            self.recording,
            self.context,
            "gr-satellites",
            chunk_size=128,
        )

        self.assertEqual(
            [len(data) for data in received],
            [1200, 1200, 200],
        )

        self.assertEqual(
            b"".join(received),
            self.original,
        )

        self.assertEqual(starts, [
            "2026-12-25T16:00:00+00:00",
            "2026-12-25T16:01:00+00:00",
            "2026-12-25T16:02:00+00:00",
        ])

        self.assertEqual(len(messages), 3)

        self.assertEqual(
            self.path.read_bytes(),
            self.original,
        )

    def test_repeated_payloads_preserved(self):
        def decoder(chunks, context):
            list(chunks)

            return [
                {"payload_hex": "ABCD"},
                {"payload_hex": "ABCD"},
            ]

        messages = decode_windows(
            decoder,
            self.recording,
            self.context,
            "gr-satellites",
        )

        self.assertEqual(len(messages), 6)

        self.assertEqual(
            [
                m["metadata"]["decode_window"]["index"]
                for m in messages
            ],
            [1, 1, 2, 2, 3, 3],
        )

    def test_continuous_protocols_unchanged(self):
        for protocol, name in [
            ("CW", "cw"),
            ("LRPT", "satdump"),
        ]:
            with self.subTest(protocol=protocol):
                context = {
                    **self.context,
                    "protocol": protocol,
                }

                calls = []

                def decoder(chunks, received_context):
                    calls.append(b"".join(chunks))

                    self.assertIs(
                        received_context,
                        context,
                    )

                    return {"payload_hex": "ABCD"}

                result = decode_windows(
                    decoder,
                    self.recording,
                    context,
                    name,
                    read_full_recording=lambda: iter(
                        [self.original]
                    ),
                )

                self.assertEqual(
                    calls,
                    [self.original],
                )

                self.assertEqual(
                    result,
                    {"payload_hex": "ABCD"},
                )

    def test_frame_counts_aggregated(self):
        def decoder(chunks, context):
            list(chunks)

            context["_frame_counts"] = {
                "decoded": 2,
                "crc_valid": 2,
            }

            return [
                {"payload_hex": "ABCD"},
                {"payload_hex": "EF01"},
            ]

        messages = decode_windows(
            decoder,
            self.recording,
            self.context,
            "gr-satellites",
        )

        counts = self.context["_frame_counts"]

        self.assertEqual(len(messages), 6)
        self.assertEqual(counts["decoded"], 6)
        self.assertEqual(counts["crc_valid"], 6)
        self.assertEqual(counts["decode_window_count"], 3)

    def test_empty_windows_do_not_discard_messages(self):
        def decoder(chunks, context):
            list(chunks)

            index = context["iq_recording"][
                "decode_window"
            ]["index"]

            if index == 2:
                return None

            return {"payload_hex": "ABCD"}

        messages = decode_windows(
            decoder,
            self.recording,
            self.context,
            "gr-satellites",
        )

        self.assertEqual(len(messages), 2)

    def test_all_empty_windows(self):
        def decoder(chunks, context):
            list(chunks)
            return None

        messages = decode_windows(
            decoder,
            self.recording,
            self.context,
            "gr-satellites",
        )

        self.assertEqual(messages, [])
        self.assertIn("_no_output", self.context)

    def test_window_failure_propagates_for_retry(self):
        def decoder(chunks, context):
            list(chunks)

            index = context["iq_recording"][
                "decode_window"
            ]["index"]

            if index == 2:
                raise RuntimeError("Decoder failure")

            return {"payload_hex": "ABCD"}

        with self.assertRaisesRegex(
            RuntimeError,
            "Decoder failure",
        ):
            decode_windows(
                decoder,
                self.recording,
                self.context,
                "gr-satellites",
            )

    def test_generator_output(self):
        def decoder(chunks, context):
            list(chunks)
            yield {"payload_hex": "ABCD"}

        messages = decode_windows(
            decoder,
            self.recording,
            self.context,
            "gr-satellites",
        )

        self.assertEqual(len(messages), 3)


if __name__ == "__main__":
    unittest.main()
