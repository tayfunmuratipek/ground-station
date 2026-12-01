import unittest

from app.simulated_iq_source import SimulatedIQSource


class TestSimulatedIQSource(unittest.TestCase):

    def test_metadata(self):
        source = SimulatedIQSource()

        metadata = source.get_metadata()

        self.assertEqual(
            metadata["sample_format"],
            "ci8_interleaved",
        )
        self.assertEqual(
            metadata["source_type"],
            "simulated",
        )
        self.assertEqual(
            metadata["sample_rate_hz"],
            48000,
        )

    def test_generated_data_size(self):
        source = SimulatedIQSource(
            sample_rate_hz=48000,
            chunk_samples=1024,
        )

        chunks = list(
            source.read_chunks(duration_seconds=1)
        )

        self.assertEqual(
            sum(len(chunk) for chunk in chunks),
            48000 * 2,
        )

    def test_chunk_size_limit(self):
        source = SimulatedIQSource(
            sample_rate_hz=48000,
            chunk_samples=1024,
        )

        chunks = list(
            source.read_chunks(duration_seconds=1)
        )

        for chunk in chunks:
            self.assertLessEqual(len(chunk), 2048)
            self.assertEqual(len(chunk) % 2, 0)

    def test_deterministic_output(self):
        source = SimulatedIQSource(
            sample_rate_hz=48000,
            tone_frequency_hz=6000,
            chunk_samples=512,
        )

        first = b"".join(
            source.read_chunks(duration_seconds=0.1)
        )
        second = b"".join(
            source.read_chunks(duration_seconds=0.1)
        )

        self.assertEqual(first, second)

    def test_different_frequency_changes_output(self):
        first_source = SimulatedIQSource(
            tone_frequency_hz=6000,
        )
        second_source = SimulatedIQSource(
            tone_frequency_hz=8000,
        )

        first = b"".join(
            first_source.read_chunks(duration_seconds=0.01)
        )
        second = b"".join(
            second_source.read_chunks(duration_seconds=0.01)
        )

        self.assertNotEqual(first, second)

    def test_invalid_sample_rate(self):
        with self.assertRaises(ValueError):
            SimulatedIQSource(sample_rate_hz=0)

    def test_invalid_frequency(self):
        with self.assertRaises(ValueError):
            SimulatedIQSource(
                sample_rate_hz=48000,
                tone_frequency_hz=24000,
            )

    def test_invalid_amplitude(self):
        with self.assertRaises(ValueError):
            SimulatedIQSource(amplitude=128)

    def test_invalid_chunk_size(self):
        with self.assertRaises(ValueError):
            SimulatedIQSource(chunk_samples=0)

    def test_invalid_duration(self):
        source = SimulatedIQSource()

        with self.assertRaises(ValueError):
            list(source.read_chunks(duration_seconds=0))

    def test_negative_duration(self):
        source = SimulatedIQSource()

        with self.assertRaises(ValueError):
            list(source.read_chunks(duration_seconds=-1))


if __name__ == "__main__":
    unittest.main()
