import unittest
from unittest.mock import Mock, patch

from app.capture_pipeline import CapturePipeline
from app.signal_profiles import channel_profile


CENTER = 137_506_250
RATE = 2_000_000
CHANNELS = {137_100_000, 137_900_000, 137_912_500}


class MeteorWidebandTests(unittest.TestCase):

    def dispatch(self, norad=59051, rate=RATE, center=CENTER,
                 frequency=137_100_000, duplicate=False):

        transmitter = {
            "norad_id": norad,
            "satellite_name": "METEOR TEST",
            "frequency_type": "exact",
            "low_hz": frequency,
            "high_hz": frequency,
            "modulation": "OQPSK",
            "framing": "LRPT",
            "mode": "LRPT",
            "transmitter_name": "LRPT",
        }

        transmitters = [transmitter]

        if duplicate:
            transmitters.append(dict(transmitter))

        decoder = Mock()
        decoder.registry = None
        decoder.process_recording.return_value = {
            "status": "pending",
            "messages_saved": 0,
        }

        pipeline = CapturePipeline(
            segment_manager=Mock(),
            iq_storage=Mock(),
            decoder_pipeline=decoder,
        )

        metadata = {
            "sample_rate_hz": rate,
            "center_frequency_hz": center,
            "transmitters": transmitters,
        }

        recording = {
            "iq_file_path": "/tmp/meteor-test.iq",
            "metadata": metadata,
        }

        with patch(
            "app.capture_pipeline.database.record_decode_dispatch_result"
        ):
            pipeline._decode_recording(
                recording,
                metadata,
                "meteor-test-session",
                123,
                enqueue_only=True,
            )

        return [
            call.kwargs
            for call in decoder.process_recording.call_args_list
        ]

    def assert_expected_channels(self, calls, norad):
        expected = {137_100_000, 137_900_000}
        self.assertEqual(len(calls), len(expected))
        self.assertEqual(calls[0]["context"]["frequency_hz"], 137900000)

        self.assertEqual(
            {call["context"]["frequency_hz"] for call in calls},
            expected,
        )

        for call in calls:
            self.assertEqual(
                call["iq_file_path"],
                "/tmp/meteor-test.iq",
            )
            self.assertEqual(
                call["context"]["norad_id"], norad
            )
            self.assertEqual(
                call["context"]["protocol"], "LRPT"
            )
            self.assertEqual(
                call["context"]["capture_segment_id"], 123
            )
            self.assertTrue(call["enqueue_only"])

    def test_meteor_m2_4_two_channels(self):
        self.assert_expected_channels(
            self.dispatch(norad=59051), 59051
        )

    def test_meteor_m2_3_two_channels(self):
        self.assert_expected_channels(
            self.dispatch(
                norad=57166,
                frequency=137_900_000,
            ),
            57166,
        )

    def test_duplicate_transmitters(self):
        self.assert_expected_channels(
            self.dispatch(duplicate=True), 59051
        )

    def test_1024_khz_at_137650_only_dispatches_upper_lrpt_channel(self):
        calls = self.dispatch(
            rate=1_024_000, center=137_650_000, frequency=137_900_000,
        )
        self.assertEqual(
            [call["context"]["frequency_hz"] for call in calls], [137_900_000],
        )

    def test_legacy_narrowband_recording(self):
        calls = self.dispatch(
            rate=240_000,
            center=137_100_000,
        )

        self.assertEqual(len(calls), 1)
        self.assertEqual(
            calls[0]["context"]["frequency_hz"],
            137_100_000,
        )

    def test_outside_recorded_band(self):
        calls = self.dispatch(center=136_500_000)

        self.assertEqual(len(calls), 1)
        self.assertEqual(
            calls[0]["context"]["frequency_hz"],
            137_100_000,
        )

    def test_lrpt_channel_profile(self):
        profile = channel_profile({
            "norad_id": 59051,
            "frequency_hz": 137_100_000,
            "protocol": "LRPT",
            "modulation": "OQPSK",
            "data_formats": ["LRPT"],
            "symbol_rate": None,
        })

        self.assertIsNotNone(profile)

        bandwidth, minimum_rate, _ = profile

        factor = next(
            (
                factor
                for factor in range(
                    RATE // minimum_rate, 0, -1
                )
                if RATE % factor == 0
            ),
            1,
        )

        output_rate = RATE // factor

        print(
            f"\nLRPT bandwidth: {bandwidth} Hz"
            f"\nLRPT minimum rate: {minimum_rate} S/s"
            f"\nDecimation: {factor}"
            f"\nLRPT output rate: {output_rate} S/s"
        )

        self.assertGreaterEqual(output_rate, minimum_rate)
        self.assertGreaterEqual(output_rate, bandwidth)
        self.assertLessEqual(output_rate, 250_000)


if __name__ == "__main__":
    unittest.main()
