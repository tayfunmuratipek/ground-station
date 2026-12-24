import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

import numpy as np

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

    def test_selected_satyaml_transport_dependencies(self):
        import copy
        import yaml

        for multiple in (False, True):
            for required in ([], ["KISS"], ["KISS", "KISS2"]):
                with self.subTest(multiple=multiple, required=required):
                    transmitter = {
                        "frequency": 145800000,
                        "modulation": "BPSK",
                        "baudrate": 9600,
                        "framing": "CCSDS Concatenated",
                        "transports": required,
                    }

                    installed = {
                        "name": "Test Satellite",
                        "norad": 25544,
                        "data": {"Telemetry": "unknown"},
                        "transmitters": {"Selected": transmitter},
                        "transports": {
                            name: {
                                "protocol": "KISS no control byte",
                                "data": ["Telemetry"],
                            }
                            for name in ("KISS", "KISS2", "Unused")
                        },
                    }

                    if multiple:
                        installed["transmitters"]["Other"] = {
                            **transmitter,
                            "transports": ["Unused"],
                        }

                    original = copy.deepcopy(installed)
                    self.decoder.waveforms = {25544: installed}

                    def inspect_yaml(**call):
                        selected = yaml.safe_load(
                            Path(call["norad_id"]).read_text()
                        )

                        self.assertEqual(
                            selected["transmitters"],
                            {"Selected": transmitter},
                        )
                        self.assertEqual(
                            selected["transports"],
                            {
                                key: installed["transports"][key]
                                for key in required
                            },
                        )
                        self.assertEqual(
                            selected["data"], installed["data"]
                        )

                        call["kiss_path"].write_bytes(b"")

                    with patch(
                        "app.gr_satellites_decoder.match",
                        return_value=("Selected", 9600),
                    ), patch(
                        "app.gr_satellites_decoder.channel_profile",
                        return_value=None,
                    ), patch.object(
                        self.decoder,
                        "_run_gr_satellites",
                        side_effect=inspect_yaml,
                    ) as run:
                        self.decoder.decode(
                            iter([b"\\x01\\x02"]),
                            copy.deepcopy(self.context),
                        )
                        run.assert_called_once()

                    self.assertEqual(installed, original)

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

    def test_timeout_keeps_only_complete_frames(self):
        from app.gr_satellites_decoder import GrSatellitesTimeout
        frame = self.make_kiss_frame(0, b"abc")

        def stop(**kwargs):
            kwargs["kiss_path"].write_bytes(frame + frame[:-1])
            raise GrSatellitesTimeout("timed out")

        with patch.object(self.decoder, "_run_gr_satellites", side_effect=stop):
            result = self.decoder.decode(iter([bytes(24)]), self.context)
        self.assertEqual([x["payload_hex"].lower() for x in result], ["616263"])
        self.assertTrue(result[0]["metadata"]["decoder_timed_out"])

    def test_timeout_with_only_incomplete_frame_stays_failed(self):
        from app.gr_satellites_decoder import GrSatellitesTimeout

        def stop(**kwargs):
            kwargs["kiss_path"].write_bytes(self.make_kiss_frame(0, b"abc")[:-1])
            raise GrSatellitesTimeout("timed out")

        with patch.object(self.decoder, "_run_gr_satellites", side_effect=stop):
            with self.assertRaises(GrSatellitesTimeout):
                self.decoder.decode(iter([bytes(24)]), self.context)

    def test_dekart_profile_and_mobitex_validation(self):
        import yaml
        from app.message_archive import normalize_message
        from app.message_verification import classify

        profile = yaml.safe_load(
            Path("config/satyaml/DEKART.yml").read_text()
        )

        self.decoder.waveforms = {46493: profile}
        self.decoder.custom_profile_ids = {46493}

        context = {
            **self.context,
            "norad_id": 46493,
            "satellite_name": "DEKART",
            "frequency_hz": 437000000,
            "protocol": "MOBITEX",
            "modulation": "FSK",
            "symbol_rate": 4800,
        }

        def make_frame(mask):
            return (
                bytes([0xEB, 20])
                + bytes(360)
                + bytes([0xAA])
                + mask.to_bytes(4, "little")
                + bytes([0xBB])
            )

        def run(**kwargs):
            selected = yaml.safe_load(
                Path(kwargs["norad_id"]).read_text()
            )

            tx = next(iter(selected["transmitters"].values()))

            self.assertEqual(selected["norad"], 46493)
            self.assertEqual(tx["deviation"], 1200)
            self.assertEqual(tx["baudrate"], 4800)
            self.assertEqual(tx["framing"], "Mobitex")

            kwargs["kiss_path"].write_bytes(
                b"".join(
                    self.make_kiss_frame(0, make_frame(mask))
                    for mask in (0, 1, 0xFFFFF)
                )
            )

        with patch(
            "app.gr_satellites_decoder.channel_profile",
            return_value=None,
        ), patch.object(
            self.decoder,
            "_run_gr_satellites",
            side_effect=run,
        ):
            messages = self.decoder.decode(
                iter([bytes(24)]), context
            )

        self.assertEqual(len(messages), 2)

        valid, partial = messages

        self.assertEqual(valid["decode_status"], "decoded")
        self.assertTrue(valid["metadata"]["crc_valid"])

        self.assertEqual(partial["decode_status"], "partial")
        self.assertFalse(partial["metadata"]["crc_valid"])

        normalized = normalize_message(partial)

        self.assertEqual(normalized["decode_status"], "partial")
        self.assertEqual(
            classify(normalized)["publication_status"],
            "technical_only",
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

    def test_isolates_two_profiles_from_one_doppler_shifted_iq_recording(self):
        rate = 384_000
        center = 436_365_000
        samples = np.arange(rate // 10) / rate
        configs = [
            (41557, center + 80_000, "NUSAT", "FSK", 40_000, 192_000, 55),
            (12345, center - 90_000, "AX25", "AFSK", 1_200, 48_000, 25),
        ]
        wave = np.zeros(len(samples), dtype=complex)
        for norad, frequency, *_rest, amplitude in configs:
            shift = 500 if norad == 41557 else -300
            phase = (frequency - center + shift + 2_000) * samples + 500 * samples**2
            wave += amplitude * np.exp(2j * np.pi * phase)
        raw = np.rint(np.column_stack((wave.real, wave.imag))).astype(np.int8).tobytes()

        def doppler(norad, frequency, time):
            start = time.replace(second=0, microsecond=0)
            shift = 500 if norad == 41557 else -300
            return {"doppler_shift_hz": shift + 1000 * (time - start).total_seconds()}

        decoder = GrSatellitesDecoder(doppler_at=doppler)
        recording = self.context["iq_recording"]
        recording["file_size_bytes"] = len(raw)
        recording["metadata"].update(center_frequency_hz=center, sample_rate_hz=rate)

        for norad, frequency, protocol, modulation, baud, output_rate, amplitude in configs:
            with self.subTest(protocol=protocol):
                def inspect_input(**call):
                    self.assertEqual(call["sample_rate_hz"], output_rate)
                    iq = np.fromfile(call["input_path"], dtype="<i2").reshape(-1, 2) / 256
                    complex_iq = iq[:, 0] + 1j * iq[:, 1]
                    self.assertEqual(len(complex_iq), output_rate // 10)
                    reference = np.exp(2j * np.pi * 2_000 * np.arange(len(iq)) / output_rate)
                    residual = complex_iq[400:-400] - amplitude * reference[400:-400]
                    self.assertLess(float(np.sqrt(np.mean(np.abs(residual)**2))), 1.5)
                    address = bytes(x << 1 for x in b"DEST  ") + b"\x60"
                    address += bytes(x << 1 for x in b"SOURCE") + b"\x61"
                    call["kiss_path"].write_bytes(self.make_kiss_frame(0, address + b"\x03\xf0ok"))

                with patch.object(decoder, "_run_gr_satellites", side_effect=inspect_input):
                    messages = decoder.decode(
                        (raw[offset:offset + 4096] for offset in range(0, len(raw), 4096)),
                        {**self.context, "norad_id": norad, "protocol": protocol,
                         "modulation": modulation, "symbol_rate": baud, "frequency_hz": frequency},
                    )
                self.assertEqual(messages[0]["frequency_hz"], frequency)

    def test_unisat_6_channel_extraction_rejects_truncated_ax25(self):
        rate = 384_000
        center = 437_300_000
        frequency = 437_421_000
        seconds = np.arange(rate // 10) / rate
        wave = 40 * np.exp(2j * np.pi * (frequency - center + 1_000) * seconds)
        raw = np.rint(np.column_stack((wave.real, wave.imag))).astype(np.int8).tobytes()
        context = {
            **self.context, "norad_id": 40012, "satellite_name": "UNISAT-6",
            "protocol": "AX25", "modulation": "FSK",
            "symbol_rate": 9_600, "frequency_hz": frequency,
        }
        recording = context["iq_recording"]
        recording["file_size_bytes"] = len(raw)
        recording["metadata"].update(center_frequency_hz=center, sample_rate_hz=rate)
        decoder = GrSatellitesDecoder(doppler_at=lambda *_: {"doppler_shift_hz": 1_000})
        address = bytes(letter << 1 for letter in b"DEST  ") + b"\x60"
        address += bytes(letter << 1 for letter in b"SOURCE") + b"\x61"
        valid_frame = address + b"\x03\xf0payload"

        def inspect_input(**call):
            self.assertEqual(call["sample_rate_hz"], 96_000)
            iq = np.fromfile(call["input_path"], dtype="<i2").reshape(-1, 2) / 256
            np.testing.assert_allclose(iq[400:-400, 0], 40, atol=1)
            np.testing.assert_allclose(iq[400:-400, 1], 0, atol=1)
            call["kiss_path"].write_bytes(
                self.make_kiss_frame(0, bytes.fromhex("649B3D31DBB0531C5D5F95"))
                + self.make_kiss_frame(0, valid_frame)
            )

        with patch.object(decoder, "_run_gr_satellites", side_effect=inspect_input):
            messages = decoder.decode(iter([raw]), context)
        self.assertEqual([message["payload_hex"] for message in messages], [valid_frame.hex()])
        self.assertEqual(messages[0]["frequency_hz"], frequency)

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

class LiveChannelTests(unittest.TestCase):
    def test_live_profiles_remove_chirp_and_tuning_offset(self):
        from app.signal_profiles import channel_profile
        for protocol, mode, rate, norad, hz in [
            ("AX25","BPSK",1200,43786,145860000),
            ("AX25","FSK",None,46504,435600000),
            ("AX25","FSK",19200,43758,437250000),
            ("AX100","MSK",None,56745,436000000),
            ("AX100","FSK",4800,56744,437800000),
            ("MOBITEX","FSK",4800,46493,437000000),
        ]:
            with self.subTest(protocol=protocol, mode=mode, rate=rate):
                profile = channel_profile(dict(protocol=protocol, modulation=mode,
                    symbol_rate=rate, norad_id=norad, frequency_hz=hz))
                t = np.arange(24000) / 240000
                wave = 60*np.exp(2j*np.pi*((4672+8000)*t-50*t*t))
                iq = np.rint(np.column_stack((wave.real,wave.imag))).astype('i1').tobytes()
                meta = dict(sample_rate_hz=240000,center_frequency_hz=hz-4672,norad_id=norad)
                rec = dict(file_size_bytes=len(iq),metadata=dict(started_at="2026-12-17T10:00:00+00:00"))
                decoder = GrSatellitesDecoder(doppler_at=lambda n,f,dt:
                    {"doppler_shift_hz":8000-100*dt.microsecond/1e6})
                out = decoder._prepare_channel(rec,meta,[iq[:2432],iq[2432:]],hz,profile)
                samples = np.frombuffer(b"".join(out),dtype="i1").reshape(-1,2)
                self.assertEqual(len(samples),meta['sample_rate_hz']//10)
                np.testing.assert_allclose(samples[400:-400,0],60,atol=2)
                np.testing.assert_allclose(samples[400:-400,1],0,atol=2)
