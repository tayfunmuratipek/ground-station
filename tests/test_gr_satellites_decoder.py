import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from app.gr_satellites_decoder import (
    GrSatellitesDecoder,
    GrSatellitesDecoderError,
    register_gr_satellites_decoder,
)


class TestGrSatellitesDecoder(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.recording_path = (
            Path(self.temp_dir.name) / "recording.iq"
        )

        self.context = {
            "iq_recording": {
                "iq_file_path": str(self.recording_path),
                "metadata": {
                    "norad_id": 25544,
                    "satellite_name": "ISS",
                    "center_frequency_hz": 145800000,
                    "sample_rate_hz": 48000,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Simulated IQ Source",
                    "started_at": "2026-11-30T12:00:00+00:00",
                },
            }
        }

        self.decoder = GrSatellitesDecoder(
            executable="/usr/bin/gr_satellites",
            timeout_seconds=30,
        )

    def make_kiss_frame(self, command, payload):
        from app.kiss_parser import FEND, FESC, TFEND, TFESC

        escaped = bytearray()

        for value in payload:
            if value == FEND:
                escaped.extend([FESC, TFEND])
            elif value == FESC:
                escaped.extend([FESC, TFESC])
            else:
                escaped.append(value)

        return bytes([FEND, command]) + bytes(escaped) + bytes([FEND])

    def make_timestamp_frame(self, timestamp_ms):
        from app.kiss_parser import FEND

        payload = (
            b"\x09"
            + int(timestamp_ms).to_bytes(8, "big")
        )

        return bytes([FEND]) + payload + bytes([FEND])

    def fake_process(self, command, **kwargs):
        self.assertEqual(
            command[0],
            "/usr/bin/gr_satellites",
        )

        self.assertEqual(command[1], "25544")
        self.assertIn("--rawint16", command)
        self.assertIn("--iq", command)
        self.assertIn("--samp_rate", command)
        self.assertIn("--start_time", command)
        self.assertIn("--kiss_out", command)

        self.assertEqual(
            kwargs["env"]["GR_SATELLITES_SUBMIT_TLM"],
            "0",
        )

        kiss_index = command.index("--kiss_out")
        kiss_path = Path(command[kiss_index + 1])

        kiss_data = (
            self.make_timestamp_frame(1796040000000)
            + self.make_kiss_frame(0x00, b"\x01\x02\x03")
        )

        kiss_path.write_bytes(kiss_data)

        return Mock(
            returncode=0,
            stdout="",
            stderr="",
        )

    def test_context_satellite_overrides_recording_metadata(self):
        context = {
            **self.context,
            "norad_id": 12345,
            "satellite_name": "Second Satellite",
        }

        recording, metadata = (
            self.decoder._get_recording_metadata(context)
        )

        self.assertEqual(metadata["norad_id"], 12345)
        self.assertEqual(
            metadata["satellite_name"],
            "Second Satellite",
        )
        self.assertEqual(
            metadata["sample_rate_hz"],
            48000,
        )
        self.assertEqual(
            metadata["center_frequency_hz"],
            145800000,
        )

        self.assertEqual(
            recording["metadata"]["norad_id"],
            25544,
        )
        self.assertEqual(
            recording["metadata"]["satellite_name"],
            "ISS",
        )

    def test_recording_metadata_is_preserved_without_override(self):
        recording, metadata = (
            self.decoder._get_recording_metadata(self.context)
        )

        self.assertEqual(metadata["norad_id"], 25544)
        self.assertEqual(metadata["satellite_name"], "ISS")
        self.assertIs(
            recording["metadata"],
            self.context["iq_recording"]["metadata"],
        )

    def test_successful_decode(self):
        iq_data = bytes([
            100, 0,
            50, 25,
            0, 100,
            255, 128,
        ])

        with patch(
            "app.gr_satellites_decoder.subprocess.run",
            side_effect=self.fake_process,
        ):
            messages = self.decoder.decode(
                iter([iq_data]),
                self.context,
            )

        self.assertEqual(len(messages), 1)

        message = messages[0]

        self.assertEqual(message["norad_id"], 25544)
        self.assertEqual(message["satellite_name"], "ISS")
        self.assertEqual(message["frequency_hz"], 145800000)
        self.assertEqual(message["decoder"], "gr-satellites")
        self.assertEqual(message["message_type"], "kiss_frame")
        self.assertEqual(message["payload_hex"], "010203")
        self.assertEqual(message["decode_status"], "decoded")

        self.assertEqual(
            message["captured_at"],
            "2026-11-30T12:00:00+00:00",
        )

    def test_multiple_iq_chunks(self):
        chunks = [
            b"\x01\x02",
            b"\x03\x04",
            b"\x05\x06",
        ]

        with patch(
            "app.gr_satellites_decoder.subprocess.run",
            side_effect=self.fake_process,
        ):
            messages = self.decoder.decode(
                iter(chunks),
                self.context,
            )

        self.assertEqual(len(messages), 1)

    def test_decoder_scratch_budget_fails_before_subprocess(self):
        scratch = Path(self.temp_dir.name) / "scratch"
        scratch.mkdir()
        (scratch / "previous-job").write_bytes(b"old")
        decoder = GrSatellitesDecoder(
            scratch_dir=scratch, scratch_max_bytes=6, scratch_min_free_bytes=0,
        )
        with patch.object(decoder, "_run_gr_satellites") as run:
            with self.assertRaisesRegex(GrSatellitesDecoderError, "scratch budget"):
                decoder.decode(iter([b"ab"]), self.context)
        run.assert_not_called()
        self.assertEqual(list(scratch.iterdir()), [scratch / "previous-job"])

    def test_empty_iq_input_rejected(self):
        with self.assertRaises(GrSatellitesDecoderError):
            self.decoder.decode(
                iter([]),
                self.context,
            )

    def test_invalid_sample_format_rejected(self):
        context = {
            "iq_recording": {
                "metadata": {
                    **self.context["iq_recording"]["metadata"],
                    "sample_format": "complex64",
                }
            }
        }

        with self.assertRaises(GrSatellitesDecoderError):
            self.decoder.decode(iter([b"\x01\x02"]), context)

    def test_missing_recording_metadata_rejected(self):
        with self.assertRaises(GrSatellitesDecoderError):
            self.decoder.decode(
                iter([b"\x01\x02"]),
                {},
            )

    def test_invalid_norad_id_rejected(self):
        context = {
            "iq_recording": {
                "metadata": {
                    **self.context["iq_recording"]["metadata"],
                    "norad_id": -1,
                }
            }
        }

        with self.assertRaises(GrSatellitesDecoderError):
            self.decoder.decode(iter([b"\x01\x02"]), context)

    def test_invalid_sample_rate_rejected(self):
        context = {
            "iq_recording": {
                "metadata": {
                    **self.context["iq_recording"]["metadata"],
                    "sample_rate_hz": 0,
                }
            }
        }

        with self.assertRaises(GrSatellitesDecoderError):
            self.decoder.decode(iter([b"\x01\x02"]), context)

    def test_missing_start_time_rejected(self):
        context = {
            "iq_recording": {
                "metadata": {
                    **self.context["iq_recording"]["metadata"],
                    "started_at": None,
                }
            }
        }

        with self.assertRaises(GrSatellitesDecoderError):
            self.decoder.decode(iter([b"\x01\x02"]), context)

    def test_invalid_start_time_rejected(self):
        context = {
            "iq_recording": {
                "metadata": {
                    **self.context["iq_recording"]["metadata"],
                    "started_at": "not-a-date",
                }
            }
        }

        with self.assertRaises(GrSatellitesDecoderError):
            self.decoder.decode(iter([b"\x01\x02"]), context)

    def test_utc_timestamp_normalization(self):
        result = GrSatellitesDecoder._normalize_start_time(
            "2026-11-30T13:00:00+01:00"
        )

        self.assertEqual(
            result,
            "2026-11-30T12:00:00",
        )

    def test_non_bytes_iq_chunk_rejected(self):
        with self.assertRaises(GrSatellitesDecoderError):
            self.decoder.decode(
                iter(["invalid"]),
                self.context,
            )

    def test_gr_satellites_failure(self):
        with patch(
            "app.gr_satellites_decoder.subprocess.run",
            return_value=Mock(
                returncode=1,
                stdout="",
                stderr="Synthetic decoder failure",
            ),
        ):
            with self.assertRaises(GrSatellitesDecoderError):
                self.decoder.decode(
                    iter([b"\x01\x02"]),
                    self.context,
                )

    def test_gr_satellites_timeout(self):
        import subprocess

        with patch(
            "app.gr_satellites_decoder.subprocess.run",
            side_effect=subprocess.TimeoutExpired(
                cmd="gr_satellites",
                timeout=30,
            ),
        ):
            with self.assertRaises(GrSatellitesDecoderError):
                self.decoder.decode(
                    iter([b"\x01\x02"]),
                    self.context,
                )

    def test_missing_kiss_output_rejected(self):
        with patch(
            "app.gr_satellites_decoder.subprocess.run",
            return_value=Mock(
                returncode=0,
                stdout="",
                stderr="",
            ),
        ):
            with self.assertRaises(GrSatellitesDecoderError):
                self.decoder.decode(
                    iter([b"\x01\x02"]),
                    self.context,
                )

    def test_nonzero_kiss_command_ignored(self):
        from app.kiss_parser import FEND

        kiss_data = self.make_kiss_frame(
            0x01,
            b"\xAA\xBB",
        )

        with patch(
            "app.gr_satellites_decoder.subprocess.run",
            side_effect=lambda command, **kwargs: self._write_kiss(
                command,
                kiss_data,
            ),
        ):
            messages = self.decoder.decode(
                iter([b"\x01\x02"]),
                self.context,
            )

        self.assertEqual(messages, [])

    @staticmethod
    def _write_kiss(command, kiss_data):
        kiss_path = Path(
            command[command.index("--kiss_out") + 1]
        )
        kiss_path.write_bytes(kiss_data)

        return Mock(
            returncode=0,
            stdout="",
            stderr="",
        )

    def test_original_iq_recording_is_not_modified(self):
        original = b"\x01\x02\x03\x04"
        self.recording_path.write_bytes(original)

        with patch(
            "app.gr_satellites_decoder.subprocess.run",
            side_effect=self.fake_process,
        ):
            self.decoder.decode(
                iter([b"\x10\x20"]),
                self.context,
            )

        self.assertEqual(
            self.recording_path.read_bytes(),
            original,
        )

    def test_telemetry_submission_disabled(self):
        with patch(
            "app.gr_satellites_decoder.subprocess.run",
            side_effect=self.fake_process,
        ) as mocked_run:
            self.decoder.decode(
                iter([b"\x01\x02"]),
                self.context,
            )

        environment = mocked_run.call_args.kwargs["env"]

        self.assertEqual(
            environment["GR_SATELLITES_SUBMIT_TLM"],
            "0",
        )

class TestGrSatellitesDecoderRegistration(unittest.TestCase):

    def test_register_available_decoder(self):
        from app.decoder_registry import DecoderRegistry

        registry = DecoderRegistry()
        supported_ids = {25544, 43466}

        with patch(
            "app.gr_satellites_decoder.Path.is_file",
            return_value=True,
        ):
            with patch(
                "app.gr_satellites_decoder.os.access",
                return_value=True,
            ):
                with patch(
                    "app.gr_satellites_decoder.load_supported_norad_ids",
                    return_value=supported_ids,
                ):
                    result = register_gr_satellites_decoder(registry)

        self.assertEqual(result, "gr-satellites")

        definition = registry.get("gr-satellites")

        self.assertTrue(definition.available)
        self.assertTrue(definition.fallback)
        self.assertEqual(
            definition.supported_norad_ids,
            supported_ids,
        )
        self.assertEqual(
            definition.metadata["profile_count"],
            2,
        )

    def test_register_unavailable_decoder(self):
        from app.decoder_registry import DecoderRegistry

        registry = DecoderRegistry()

        with patch(
            "app.gr_satellites_decoder.Path.is_file",
            return_value=False,
        ):
            with patch(
                "app.gr_satellites_decoder.load_supported_norad_ids",
                return_value={25544},
            ):
                result = register_gr_satellites_decoder(registry)

        self.assertEqual(result, "gr-satellites")

        definition = registry.get("gr-satellites")

        self.assertFalse(definition.available)
        self.assertIsNone(definition.decoder)

    def test_register_decoder_when_profile_loading_fails(self):
        from app.decoder_registry import DecoderRegistry

        registry = DecoderRegistry()

        with patch(
            "app.gr_satellites_decoder.Path.is_file",
            return_value=True,
        ):
            with patch(
                "app.gr_satellites_decoder.os.access",
                return_value=True,
            ):
                with patch(
                    "app.gr_satellites_decoder.load_supported_norad_ids",
                    side_effect=GrSatellitesDecoderError(
                        "Profile directory unavailable"
                    ),
                ):
                    result = register_gr_satellites_decoder(registry)

        self.assertEqual(result, "gr-satellites")

        definition = registry.get("gr-satellites")

        self.assertFalse(definition.available)
        self.assertIsNone(definition.decoder)
        self.assertEqual(
            definition.metadata["profile_count"],
            0,
        )
        self.assertEqual(
            definition.metadata["profile_error"],
            "Profile directory unavailable",
        )

if __name__ == "__main__":
    unittest.main()
