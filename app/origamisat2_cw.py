"""OrigamiSat-2 CW housekeeping telemetry.

Source:
ORI-2-0027e-OPR, version 1.1, 2026-04-20.
Institute of Science Tokyo.

The specification defines a 28-byte big-endian payload
following the JS1YRU ORIGAMI2 header.

No checksum is specified. Structural validity does not
establish reception integrity.
"""

import re
from datetime import datetime, timezone

VERSION = "0.1.0"
NORAD_ID = 68795
CALLSIGN = "JS1YRU"
SATELLITE_NAME = "ORIGAMI2"
PAYLOAD_BYTES = 28

HEADER = re.compile(
    r"(?<![A-Z0-9?])JS1YRU\s*ORIGAMI2(?![A-Z0-9?])"
)

OPERATING_MODES = {
    0: "safe",
    1: "normal",
    2: "survival",
    6: "initial",
}

UVC_LEVELS = {
    0: "startup_successful",
    1: "level_1",
    2: "level_2",
    3: "switch_to_normal",
    4: "switch_to_safe",
}

ADCS_MODES = {
    0: "START UP",
    1: "INITIAL",
    2: "BDOT",
    4: "3AXIS",
    6: "RMMEST",
    7: "EARTHPOINT",
}

SOLAR_BITS = {
    "thin_film_solar_cell": 0,
    "sap_z_plus": 1,
    "sap_z_minus": 2,
    "sap_x_minus": 3,
    "sap_y_plus_minus": 4,
}

SWITCH_BITS = {
    "imu": 0,
    "tfsc_iv": 2,
    "bus_communication_fuse_cuts": 3,
    "camera": 4,
    "adcs": 5,
    "extension_mast": 6,
    "c_band_transmitter": 7,
}


def bit_flags(value, definitions):
    return {
        name: bool(value & (1 << bit))
        for name, bit in definitions.items()
    }


def decode_payload(text):
    """Decode an explicitly aligned 28-byte payload."""

    if not isinstance(text, str):
        raise ValueError("Payload must be text")

    payload = re.sub(r"\s+", "", text.upper())

    if not re.fullmatch(r"[0-9A-F]{56}", payload):
        raise ValueError("Expected exactly 28 hexadecimal bytes")

    data = bytes.fromhex(payload)

    mode = data[0]
    mode_id = mode & 0x07
    uvc_level = (mode >> 4) & 0x07

    current_raw = int.from_bytes(data[2:4], "big")
    current_result = (current_raw - 32767) / 10.9225

    satellite_time = int.from_bytes(data[19:23], "big")

    warnings = [
        "No checksum defined in CW specification",
        "Battery current formula unit requires clarification",
    ]

    if mode_id not in OPERATING_MODES:
        warnings.append("Undocumented operating mode")

    if uvc_level not in UVC_LEVELS:
        warnings.append("Undocumented UVC level")

    if data[5] & 0xE0:
        warnings.append("Nonzero reserved solar status bits")

    if data[6] & 0x02:
        warnings.append("Nonzero unused switch bit")

    if data[13] not in ADCS_MODES:
        warnings.append("Undocumented ADCS mode")

    return {
        "parser_version": VERSION,
        "specification": "ORI-2-0027e-OPR v1.1",
        "norad_id": NORAD_ID,
        "callsign": CALLSIGN,
        "satellite_name": SATELLITE_NAME,
        "payload_hex": payload,
        "packet_type": "cw_housekeeping",
        "structure_valid": True,
        "verified": False,
        "checksum_available": False,
        "satellite_mode": {
            "raw": mode,
            "uvc_enabled": bool(mode & 0x80),
            "uvc_level_id": uvc_level,
            "uvc_level": UVC_LEVELS.get(uvc_level),
            "transition_in_progress": bool(mode & 0x08),
            "operating_mode_id": mode_id,
            "operating_mode": OPERATING_MODES.get(mode_id),
        },
        "battery_voltage_v": data[1] / 16,
        "battery_current_raw": current_raw,
        "battery_current_formula_result": round(
            current_result, 6
        ),
        "battery_current_documented_unit": "A",
        "battery_current_unit_confirmed": False,
        "battery_temperature_c": data[4] - 128,
        "solar_generation": bit_flags(data[5], SOLAR_BITS),
        "switch_status": bit_flags(data[6], SWITCH_BITS),
        "angular_velocity_deg_s": {
            "x": round(data[7] / 10 - 12.7, 1),
            "y": round(data[8] / 10 - 12.7, 1),
            "z": round(data[9] / 10 - 12.7, 1),
        },
        "last_command_ids": {
            "obc": data[10],
            "adcs": data[12],
            "raspi": data[14],
        },
        "obc_command_result_raw": data[11],
        "adcs_mode_id": data[13],
        "adcs_mode": ADCS_MODES.get(data[13]),
        "bus_temperature_c": data[15] - 128,
        "c_band_temperature_c": data[16] - 128,
        "obc_startup_count": data[17],
        "reservation_command_count": data[18],
        "satellite_unix_time": satellite_time,
        "satellite_time_utc": datetime.fromtimestamp(
            satellite_time, tz=timezone.utc
        ).isoformat(),
        "uvc_thresholds_v": {
            "normal_mode": data[23] / 10,
            "safe_mode": data[24] / 10,
            "level_1": data[25] / 10,
            "level_2": data[26] / 10,
        },
        "bus_communication_fuse_cut_count": data[27],
        "warnings": warnings,
    }


def extract_packets(text):
    """Extract complete, independently framed CW packets.

    Never combine incomplete transmissions, replace unknown
    characters, or deduplicate repeated packets.
    """

    if not isinstance(text, str):
        return []

    text = text.upper()
    headers = list(HEADER.finditer(text))
    packets = []

    for index, header in enumerate(headers):
        end = (
            headers[index + 1].start()
            if index + 1 < len(headers)
            else len(text)
        )

        body = text[header.end():end].strip()
        compact = re.sub(r"\s+", "", body)

        if not re.fullmatch(r"[0-9A-F]{56}", compact):
            continue

        packet = decode_payload(compact)
        packet["transmission_index"] = index + 1
        packet["text_start"] = header.start()
        packet["text_end"] = end
        packet["framing"] = "callsign_satellite_exact_payload"

        packets.append(packet)

    return packets
