from pathlib import Path
import tempfile
import unittest

import numpy as np

from app.iq_channelizer import IQChannelizer, extract_recording_channel
from app.iq_storage import IQStorage


class TestIQChannelizer(unittest.TestCase):

    @staticmethod
    def encode_iq(samples):
        pairs = np.column_stack((samples.real, samples.imag))
        return np.rint(pairs).astype(np.int8).tobytes()

    @staticmethod
    def decode_iq(data):
        pairs = np.frombuffer(data, dtype=np.int8).reshape(-1, 2)
        return pairs[:, 0] + 1j * pairs[:, 1]

    def test_extracts_target_and_suppresses_an_interferer_that_would_alias(self):
        sample_rate = 96_000
        indices = np.arange(9_600)
        target = 55 * np.exp(2j * np.pi * 14_000 * indices / sample_rate)
        interferer = 55 * np.exp(2j * np.pi * 39_000 * indices / sample_rate)
        raw_data = self.encode_iq(target + interferer)
        with tempfile.TemporaryDirectory() as directory:
            storage = IQStorage(base_dir=directory, min_free_bytes=0)
            original = storage.write_recording(
                raw_data,
                {
                    "norad_id": 12345,
                    "satellite_name": "Wideband",
                    "center_frequency_hz": 145_800_000,
                    "sample_rate_hz": sample_rate,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Synthetic radio",
                },
                started_at="2026-12-01T10:00:00+00:00",
            )
            result = extract_recording_channel(
                storage, original["iq_file_path"], frequency_hz=145_812_000,
                bandwidth_hz=8_000, decimation=4, norad_id=25544, satellite_name="ISS",
                doppler_track=[[0, 0], [0.1, 0]],
            )
            verified = storage.read_recording(result["iq_file_path"])
            self.assertEqual(verified["metadata"]["norad_id"], 25544)
            self.assertEqual(verified["metadata"]["sample_rate_hz"], 24_000)
            self.assertEqual(verified["metadata"]["center_frequency_hz"], 145_812_000)
            self.assertEqual(verified["metadata"]["parent_iq_sha256"], original["sha256"])
            self.assertEqual(verified["metadata"]["applied_doppler_track"], [[0, 0], [0.1, 0]])
            self.assertEqual(verified["metadata"]["started_at"], original["metadata"]["started_at"])
            self.assertEqual(Path(original["iq_file_path"]).read_bytes(), raw_data)
            output = self.decode_iq(Path(result["iq_file_path"]).read_bytes())

        self.assertEqual(len(output), len(indices) // 4)
        settled = output[120:-120]
        output_indices = np.arange(120, len(output) - 120)
        desired = np.mean(settled * np.exp(-2j * np.pi * 2_000 * output_indices / 24_000))
        aliased = np.mean(settled * np.exp(-2j * np.pi * 3_000 * output_indices / 24_000))
        self.assertAlmostEqual(desired.real, 55, delta=1)
        self.assertAlmostEqual(desired.imag, 0, delta=1)
        self.assertLess(abs(aliased), 1)

    def test_chunk_boundaries_preserve_phase_and_decimation_positions(self):
        indices = np.arange(1_003)
        raw = self.encode_iq(60 * np.exp(2j * np.pi * 13_250 * indices / 96_000))
        channelizer = IQChannelizer(96_000, 12_000, 8_000, 4)
        whole = b"".join(channelizer.convert_chunks([raw]))
        pieces = (raw[start:start + 74] for start in range(0, len(raw), 74))
        chunked = b"".join(channelizer.convert_chunks(pieces))
        self.assertEqual(len(chunked), 2 * 251)
        np.testing.assert_array_equal(self.decode_iq(chunked), self.decode_iq(whole))

    def test_changing_doppler_correction_preserves_phase_across_chunks(self):
        sample_rate = 96_000
        seconds = np.arange(9_600) / sample_rate
        # The observed carrier sweeps from -900 to +900 Hz, then back to 0.
        elapsed = seconds - 0.05
        chirp_cycles = np.where(
            seconds < 0.05,
            -900 * seconds + 18_000 * seconds**2,
            900 * elapsed - 9_000 * elapsed**2,
        )
        raw = self.encode_iq(60 * np.exp(2j * np.pi * (12_000 * seconds + chirp_cycles)))
        channelizer = IQChannelizer(
            sample_rate, 12_000, 8_000, 4,
            doppler_track=[[0, -900], [0.05, 900], [0.1, 0]],
        )
        pieces = (raw[index:index + 254] for index in range(0, len(raw), 254))
        corrected = self.decode_iq(b"".join(channelizer.convert_chunks(pieces)))
        self.assertEqual(len(corrected), len(seconds) // 4)
        np.testing.assert_allclose(corrected[120:-120], 60, atol=1)

    def test_rejects_invalid_or_incomplete_doppler_tracking(self):
        for points in ([[0.01, 0], [0.02, 0]], [[0, 0], [0, 1]], [[0, 0], [0.05, 35_000]]):
            with self.subTest(points=points), self.assertRaises(ValueError):
                IQChannelizer(96_000, 12_000, 8_000, 4, doppler_track=points)

        channelizer = IQChannelizer(96_000, 12_000, 8_000, 4, doppler_track=[[0, 0], [0.01, 0]])
        with self.assertRaisesRegex(ValueError, "does not cover"):
            list(channelizer.convert_chunks([bytes(2 * 1_000)]))

    def test_rejects_channels_without_room_for_a_filter_transition(self):
        for offset, bandwidth, decimation in (
            (47_000, 4_000, 4),
            (0, 24_000, 4),
            (0, 8_000, 7),
        ):
            with self.subTest(offset=offset, bandwidth=bandwidth, decimation=decimation):
                with self.assertRaises(ValueError):
                    IQChannelizer(96_000, offset, bandwidth, decimation)
