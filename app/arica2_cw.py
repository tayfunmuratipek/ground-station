"""ARICA-2 CW housekeeping telemetry.

Source: Aoyama Gakuin University CW beacon documentation.

Packet identity and alignment must be established externally.
No automatic framing or integrity verification is assumed.
"""

import re

VERSION = "0.2.0"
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

DEVICE_NAMES = (
    "eps",
    "sbd",
    "stx_3",
    "uhf",
    "spresense_2",
)

MODES = {
    0: "setup_before_cw",
    1: "setup_cw",
    2: "power_saving",
    3: "check_up",
    4: "grb_detection",
    5: "amateur_mission",
    6: "camera",
    7: "fake_grb_detection",
}

ANGULAR_LIMITS = (
    0.0, 0.173, 0.377, 0.615,
    0.895, 1.223, 1.609, 2.061,
    2.591, 3.213, 3.943, 4.8,
    5.805, 6.984, 8.367, 10.0,
)


def parse_bits(text, length):
    if not isinstance(text, str):
        raise ValueError("Payload must be text")

    text = text.strip().upper()

    if not re.fullmatch(
        rf"[0-9A-F]{{{length // 4}}}", text
    ):
        raise ValueError(
            f"Expected exactly {length} bits"
        )

    bits = f"{int(text, 16):0{length}b}"

    def count(start, end):
        return int(bits[start:end], 2)

    return text, count


def angular_velocity(raw):
    result = {
        "raw": raw,
        "lower_deg_s": None,
        "upper_deg_s": None,
        "interpretation": "documented_range",
    }

    if 0 <= raw <= 14:
        result["lower_deg_s"] = ANGULAR_LIMITS[raw]
        result["upper_deg_s"] = ANGULAR_LIMITS[raw + 1]

    elif raw in (15, 23, 24):
        result["interpretation"] = "ambiguous_documentation"

    elif 16 <= raw <= 29:
        index = raw - 15

        result["lower_deg_s"] = -ANGULAR_LIMITS[index + 1]
        result["upper_deg_s"] = -ANGULAR_LIMITS[index]

    elif raw == 30:
        result["upper_deg_s"] = -10.0

    else:
        result["interpretation"] = "undocumented"

    return result


def base_result(packet_type, payload):
    return {
        "packet_type": packet_type,
        "payload_hex": payload,
        "parser_version": VERSION,
        "verified": False,
    }


def decode_cw1(text):
    """Decode an explicitly aligned 64-bit CW1 payload."""

    payload, count = parse_bits(text, 64)

    result = base_result("CW1", payload)

    mode1 = count(58, 61)
    mode2 = count(61, 64)

    result.update({
        "last_uhf_command_id": count(0, 4),
        "setup_completed": bool(count(4, 5)),
        "antenna_deployed": bool(count(5, 6)),
        "spresense_1_subcores": {
            f"sub{i + 1}": bool(count(6 + i, 7 + i))
            for i in range(5)
        },
        "spresense_2_subcores": {
            f"sub{core}": bool(count(11 + i, 12 + i))
            for i, core in enumerate((1, 2, 3, 5))
        },
        "device_errors": {
            name: bool(count(15 + i, 16 + i))
            for i, name in enumerate(DEVICE_NAMES)
        },
        "ir_sensor_1_sleep_mode": bool(count(20, 21)),
        "ir_sensor_power_status_raw": count(21, 22),
        "attitude_control_possible": bool(count(22, 23)),
        "motor_driver_powered": bool(count(23, 24)),
        "imu_powered": bool(count(24, 25)),
        "power_saving_transition_count": count(25, 29),
        "spresense_1_reboot_count": count(29, 32),
        "spresense_2_reboot_count": count(32, 35),
        "spresense_communication_mode": (
            "main_to_main"
            if count(35, 36)
            else "sub5_to_sub1"
        ),
        "angular_velocity": {
            "x": angular_velocity(count(36, 41)),
            "y": angular_velocity(count(41, 46)),
            "z": angular_velocity(count(46, 51)),
        },
        "ir_sensor_2_earth_check": bool(count(51, 52)),
        "ir_sensor_1_earth_check": bool(count(52, 53)),
        "reserved_raw": count(53, 55),
        "attitude_control_count": count(55, 58),
        "spresense_1_mode_id": mode1,
        "spresense_1_mode": MODES[mode1],
        "spresense_2_mode_id": mode2,
        "spresense_2_mode": MODES[mode2],
        "warnings": [
            "Angular velocity codes 15, 23 and 24 "
            "have inconsistent documentation",
            "IR sensor power status label differs "
            "between official tables",
        ],
    })

    return result


def decode_cw2(text):
    """Decode an explicitly aligned 48-bit CW2 payload."""

    payload, count = parse_bits(text, 48)

    result = base_result("CW2", payload)

    hour = count(7, 12)
    minute = count(12, 18)
    second = count(18, 24)

    result.update({
        "reserved_raw": count(0, 4),
        "thumbnail_ready": bool(count(4, 5)),
        "jpeg_ready": bool(count(5, 6)),
        "gps_not_updated_for_six_hours": bool(count(6, 7)),
        "gps_time": {
            "hour": hour,
            "minute": minute,
            "second": second,
            "range_valid": (
                hour <= 23
                and minute <= 59
                and second <= 59
            ),
        },
        "gps_latitude_hemisphere": (
            "N" if count(24, 25) else "S"
        ),
        "gps_latitude_raw": count(25, 32),
        "gps_longitude_hemisphere": (
            "E" if count(32, 33) else "W"
        ),
        "gps_longitude_raw": count(33, 41),
        "gps_altitude_raw": count(41, 48),
        "gps_coordinates_scale_confirmed": False,
        "warnings": [
            "GPS coordinate and altitude scaling "
            "not specified in supplied documentation",
        ],
    })

    return result


def decode_cw3(text):
    """Decode an explicitly aligned 56-bit CW3 payload."""

    payload, count = parse_bits(text, 56)

    battery_temp = count(0, 9)
    radio_temp = count(23, 32)
    radio_voltage = count(36, 45)
    battery_voltage = count(48, 56)

    result = base_result("CW3", payload)

    result.update({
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
    })

    return result


PARSERS = {
    "CW1": decode_cw1,
    "CW2": decode_cw2,
    "CW3": decode_cw3,
}


def decode(text, *, packet_type=None, alignment_confirmed=False):
    if alignment_confirmed is not True:
        return None

    parser = PARSERS.get(packet_type)

    if parser is None:
        return None

    try:
        return parser(text)
    except ValueError:
        return None
