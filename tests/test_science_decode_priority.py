import json
import unittest
from unittest.mock import Mock, patch

from app.science_priority import decode_job_priority
from app.decode_retry_executor import DecodeRetryExecutor


def job(norad, frequency, decoder, modulation="", protocol=""):
    return {
        "norad_id": norad,
        "decoder_name": decoder,
        "decode_context": {
            "frequency_hz": frequency,
            "modulation": modulation,
            "protocol": protocol,
        },
    }


class ScienceDecodePriorityTests(unittest.TestCase):

    def test_meteor(self):
        self.assertEqual(
            decode_job_priority(job(57166, 137900000, "satdump")),
            100,
        )

    def test_connecta(self):
        self.assertEqual(
            decode_job_priority(
                job(55012, 401525000, "gr-satellites", "GFSK")
            ),
            35,
        )

    def test_sakhacube_sstv(self):
        self.assertEqual(
            decode_job_priority(job(67290, 437350000, "sstv")),
            45,
        )

    def test_erminaz(self):
        for norad, frequency, expected in (
            (101098, 435900000, 45),
            (101095, 145920000, 70),
            (101094, 145960000, 30),
        ):
            with self.subTest(norad=norad):
                self.assertEqual(
                    decode_job_priority(
                        job(norad, frequency, "gr-satellites", "FSK")
                    ),
                    expected,
                )

    def test_funcube(self):
        self.assertEqual(
            decode_job_priority(
                job(39444, 145935000, "gr-satellites", "BPSK")
            ),
            60,
        )

    def test_orbcomm(self):
        self.assertEqual(
            decode_job_priority(job(41182, 137500000, "orbcomm")),
            0,
        )

    def test_unknown_lora(self):
        self.assertEqual(
            decode_job_priority(job(99999, 436000000, "lora")),
            5,
        )

    def test_cw(self):
        self.assertEqual(
            decode_job_priority(job(99999, 436000000, "cw")),
            1,
        )

    def test_standard_telemetry(self):
        self.assertEqual(
            decode_job_priority(
                job(99999, 436000000, "gr-satellites", "FSK")
            ),
            30,
        )

    def test_json_context(self):
        candidate = job(
            39444, 145935000, "gr-satellites", "BPSK"
        )
        candidate["decode_context"] = json.dumps(
            candidate["decode_context"]
        )
        self.assertEqual(decode_job_priority(candidate), 60)

    def test_invalid_context(self):
        candidate = {
            "norad_id": 99999,
            "decoder_name": "gr-satellites",
            "decode_context": "invalid-json",
        }
        self.assertEqual(decode_job_priority(candidate), 30)

    def test_wrong_frequency(self):
        self.assertEqual(
            decode_job_priority(
                job(39444, 437000000, "gr-satellites", "BPSK")
            ),
            30,
        )

    def test_wrong_mode(self):
        self.assertEqual(
            decode_job_priority(job(39444, 145935000, "cw", "CW")),
            1,
        )

    def test_real_connecta_context(self):
        for baudrate in (1200, 4800):
            with self.subTest(baudrate=baudrate):
                candidate = {
                    "norad_id": 55012,
                    "decoder_name": "gr-satellites",
                    "decode_context": json.dumps({
                        "context": {
                            "frequency_hz": 401525000.0,
                            "modulation": "FSK",
                            "protocol": "AX25",
                            "symbol_rate": baudrate,
                            "satellite_name": "CONNECTA T1.2",
                            "data_formats": [],
                        }
                    }),
                }

                self.assertEqual(
                    decode_job_priority(candidate), 35
                )

    def test_real_funcube_context(self):
        candidate = {
            "norad_id": 39444,
            "decoder_name": "gr-satellites",
            "decode_context": json.dumps({
                "context": {
                    "frequency_hz": 145935000.0,
                    "modulation": "DBPSK",
                    "protocol": "SATYAML.AO-40 FEC",
                    "symbol_rate": 1200,
                }
            }),
        }

        self.assertEqual(
            decode_job_priority(candidate), 60
        )

    def test_priority_order(self):
        candidates = [
            job(99999, 436000000, "cw"),
            job(41182, 137500000, "orbcomm"),
            job(57166, 137900000, "satdump"),
            job(99999, 436000000, "lora"),
            job(39444, 145935000, "gr-satellites", "BPSK"),
            job(67290, 437350000, "sstv"),
        ]

        scores = sorted(
            map(decode_job_priority, candidates),
            reverse=True,
        )

        self.assertEqual(scores, [100, 60, 45, 5, 1, 0])

    def test_science_selection_rotation(self):
        pipeline = Mock()
        pipeline.retry_decode_job.return_value = {
            "status": "decoded"
        }

        executor = DecodeRetryExecutor(
            pipeline,
            batch_size=1,
            live_priority=True,
            science_first=True,
        )

        with patch(
            "app.decode_retry_executor.database.get_retryable_decode_jobs",
            return_value=[{"id": 1}],
        ) as fetch, patch(
            "app.decode_retry_executor.database.meteor_capture_guard",
            return_value=False,
        ):
            for _ in range(8):
                executor.execute_once()

        selections = [
            call.kwargs.get("prefer_science")
            for call in fetch.call_args_list
        ]

        self.assertEqual(
            selections,
            [True, True, True, False] * 2,
        )


if __name__ == "__main__":
    unittest.main()
