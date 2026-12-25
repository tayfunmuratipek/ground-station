import copy
import unittest

from unittest.mock import patch
from pathlib import Path

from app.cw_telemetry import enrich_messages
from app.special_decoders import RadioMode


PAYLOAD = (
    "81 7E 79 2B 84 1A 05 7A 82 75 "
    "90 00 00 00 00 83 84 8E 00 "
    "6A CC F2 5B 4B 42 48 3E 00"
)

FRAME = "JS1YRU ORIGAMI2 " + PAYLOAD


def make_message(text=FRAME):

    characters = [
        {
            "character": char,
            "start_seconds": index * 0.5,
            "end_seconds": index * 0.5 + 0.25,
        }
        for index, char in enumerate(text)
    ]

    return {
        "message_type": "morse_candidate",
        "decode_status": "decoded",
        "message_content": text,
        "captured_at": "2026-12-25T16:17:04+00:00",
        "metadata": {
            "verified": False,
            "decoder_approach": "cw_continuous",
            "continuous_recording": True,
            "satellite_media": "original-wav",
            "cw_recovery": {
                "text": text,
                "characters": characters,
                "agreement_sufficient": True,
            },
        },
    }


class CWTelemetryTests(unittest.TestCase):

    def test_origamisat2_telemetry(self):
        message = make_message()

        result = enrich_messages([message], 68795)

        telemetry = result[0]["metadata"]["cw_telemetry"]

        self.assertEqual(telemetry["packet_count"], 1)
        self.assertEqual(
            telemetry["packets"][0]["battery_voltage_v"],
            7.875,
        )

    def test_five_packets_one_recording(self):
        text = " ".join([FRAME] * 5)

        messages = enrich_messages(
            [make_message(text)], 68795
        )

        self.assertEqual(len(messages), 1)

        message = messages[0]

        self.assertEqual(message["message_content"], text)
        self.assertEqual(
            message["metadata"]["satellite_media"],
            "original-wav",
        )

        packets = message["metadata"]["cw_telemetry"]["packets"]

        self.assertEqual(len(packets), 5)

        self.assertEqual(
            [p["transmission_index"] for p in packets],
            [1, 2, 3, 4, 5],
        )

        self.assertEqual(
            len({p["reception_start_seconds"] for p in packets}),
            5,
        )

    def test_packet_timing(self):
        message = make_message("42 48 3E 00 " + FRAME)

        enrich_messages([message], 68795)

        packet = message["metadata"]["cw_telemetry"]["packets"][0]

        self.assertEqual(
            packet["reception_start_seconds"],
            packet["text_start"] * 0.5,
        )

        self.assertEqual(
            packet["reception_end_seconds"],
            (packet["text_end"] - 1) * 0.5 + 0.25,
        )

    def test_invalid_character_alignment(self):
        message = make_message()

        message["metadata"]["cw_recovery"]["characters"][0][
            "character"
        ] = "X"

        enrich_messages([message], 68795)

        packet = message["metadata"]["cw_telemetry"]["packets"][0]

        self.assertNotIn("reception_start_seconds", packet)

    def test_unknown_satellite_unchanged(self):
        message = make_message()
        original = copy.deepcopy(message)

        enrich_messages([message], 99999)

        self.assertEqual(message, original)

    def test_arica2_not_yet_enabled(self):
        message = make_message()
        original = copy.deepcopy(message)

        enrich_messages([message], 68796)

        self.assertEqual(message, original)

    def test_incomplete_packet(self):
        message = make_message(FRAME[:-3])

        enrich_messages([message], 68795)

        self.assertNotIn("cw_telemetry", message["metadata"])

    def test_unknown_character(self):
        message = make_message(FRAME.replace("79", "7?", 1))

        enrich_messages([message], 68795)

        self.assertNotIn("cw_telemetry", message["metadata"])

    def test_legacy_recovery_unchanged(self):
        message = make_message()

        message["metadata"]["decoder_approach"] = "cw_recovery"
        message["metadata"]["continuous_recording"] = False

        enrich_messages([message], 68795)

        self.assertNotIn("cw_telemetry", message["metadata"])

    def test_recovery_text_mismatch(self):
        message = make_message()
        message["metadata"]["cw_recovery"]["text"] = "OTHER"

        enrich_messages([message], 68795)

        self.assertNotIn("cw_telemetry", message["metadata"])

    def test_never_promote_to_verified(self):
        message = make_message()

        enrich_messages([message], 68795)

        metadata = message["metadata"]
        telemetry = metadata["cw_telemetry"]

        self.assertFalse(metadata["verified"])
        self.assertFalse(telemetry["verified"])
        self.assertFalse(telemetry["packets"][0]["verified"])

    def test_insufficient_agreement_remains_unverified(self):
        message = make_message()

        message["metadata"]["cw_recovery"][
            "agreement_sufficient"
        ] = False

        enrich_messages([message], 68795)

        telemetry = message["metadata"]["cw_telemetry"]

        self.assertFalse(
            telemetry["recording_agreement_sufficient"]
        )
        self.assertFalse(telemetry["verified"])

    def test_radio_decoder_integration(self):
        message = make_message()

        with patch(
            "app.radio_modes.decode",
            return_value=[message],
        ):
            result = RadioMode().process(
                Path("input.s8"),
                8000,
                message["captured_at"],
                {
                    "protocol": "CW",
                    "norad_id": 68795,
                    "frequency_hz": 437505000,
                },
            )

        self.assertEqual(len(result), 1)
        self.assertEqual(
            result[0]["metadata"]["cw_telemetry"]["packet_count"],
            1,
        )

    def test_other_protocol_unchanged(self):
        message = make_message()
        original = copy.deepcopy(message)

        with patch(
            "app.radio_modes.decode",
            return_value=[message],
        ):
            result = RadioMode().process(
                Path("input.s8"),
                8000,
                message["captured_at"],
                {
                    "protocol": "SSTV",
                    "norad_id": 68795,
                    "frequency_hz": 437505000,
                },
            )

        self.assertEqual(result, [original])


if __name__ == "__main__":
    unittest.main()
