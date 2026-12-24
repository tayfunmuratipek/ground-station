"""ARICA-2 CW housekeeping telemetry.

Source: Aoyama Gakuin University, official CW beacon documentation,
Figures 2 and 3.

Packet identity and alignment must be established externally.
"""

import re

VERSION = "0.1.0"
NORAD_ID = 68796

PDM_NAMES = (
    "icm_20948_2",
    "icm_20948_1",
    "stx_3",
    "spresense_2",
    "spresense_1",
    "gamma_ray_detector",
    "sbd",
    "nichrome_wire_cutter",
)


def decode_cw3(text):
    """Decode an explicitly identified, aligned CW3 payload."""

    if not isinstance(text, str):
        raise ValueError("CW3 payload must be text")

    text = text.strip().upper()

    if not re.fullmatch(r"[0-9A-F]{14}", text):
        raise ValueError("Expected 56 meaningful CW3 bits")

    bits = f"{int(text, 16):056b}"

    def count(start, end):
        return int(bits[start:end], 2)

    battery_temp = count(0, 9)
    radio_temp = count(23, 32)
    radio_voltage = count(36, 45)
    battery_voltage = count(48, 56)

    return {
        "packet_type": "CW3",
        "payload_hex": text,
        "parser_version": VERSION,
        "verified": False,
        "battery_board_temperature_c": round(
            0.397600 * 2 * battery_temp
            - 238.57
            + (0.397600 * 2 - 0.397600) / 2,
            4,
        ),
        "battery_heater_on": count(9, 10) == 0,
        "power_flow": (
            "discharge" if count(10, 11) else "charge"
        ),
        "pdm_status": {
            name: bool(count(11 + i, 12 + i))
            for i, name in enumerate(PDM_NAMES)
        },
        "last_sbd_command_id": count(19, 23),
        "uhf_temperature_c": round(
            (1.0331 - radio_temp * 7.2 * 0.7 / 1023)
            / 0.0056,
            4,
        ),
        "uhf_uplink_count": count(32, 36),
        "received_radio_voltage_v": round(
            radio_voltage * 7.2 * 0.7 / 1023,
            6,
        ),
        "battery_voltage_v": round(
            0.008978 * battery_voltage + 6.1,
            6,
        ),
        "raw_counts": {
            "battery_temperature": battery_temp,
            "uhf_temperature": radio_temp,
            "received_radio_voltage": radio_voltage,
            "battery_voltage": battery_voltage,
        },
    }


def decode(text, *, packet_type=None, alignment_confirmed=False):
    if packet_type != "CW3" or alignment_confirmed is not True:
        return None

    try:
        return decode_cw3(text)
    except ValueError:
        return None
