"""Experimental CAS-9 thermoelectric telemetry extraction."""

VERSION = "0.1.0"
NORAD_ID = 50466
FRAME_SIZE = 142
FUNCTION_CODE = bytes.fromhex("00010001007e")


def parse(payload):
    if not isinstance(payload, (bytes, bytearray)):
        return None

    if len(payload) != FRAME_SIZE:
        return None

    if any(b & 1 for b in payload[:6] + payload[7:13]):
        return None

    destination = bytes(b >> 1 for b in payload[:6])
    source = bytes(b >> 1 for b in payload[7:13])

    if destination not in (b"CQ    ", b"CAS9  "):
        return None

    if source != b"CAS9  ":
        return None

    if payload[6] & 1 or not payload[13] & 1:
        return None

    if payload[14] not in (0x03, 0x13):
        return None

    if payload[15] != 0xF0:
        return None

    if payload[16] != 0x01:
        return None

    if payload[17:23] != FUNCTION_CODE:
        return None

    if payload[73] > 9 or payload[75] > 9:
        return None

    fields = []

    for index, offset in ((1, 72), (2, 74)):
        raw = payload[offset:offset + 2]

        fields.append({
            "name": f"thermoelectric_generator_voltage_{index}",
            "value": raw[0] + raw[1] / 10.0,
            "unit": None,
            "category": "thermal_experiment",
            "byte_offset": offset,
            "raw_hex": raw.hex(),
            "calibration_status": "unverified",
        })

    for index, offset in ((1, 79), (2, 80)):
        raw = payload[offset:offset + 1]

        fields.append({
            "name": f"thermoelectric_generator_temperature_{index}",
            "value": int.from_bytes(raw, "big", signed=True),
            "unit": None,
            "category": "thermal_experiment",
            "byte_offset": offset,
            "raw_hex": raw.hex(),
            "calibration_status": "unverified",
        })

    return {
        "decoder": "cas9_thermal",
        "decoder_version": VERSION,
        "interpretation_status": "experimental",
        "packet_type": "CAS9_TELEMETRY_0x01",
        "application_bytes": 125,
        "science_payload_verified": False,
        "calibration_status": "unverified",
        "measurement_time_status": "unverified",
        "numeric_fields": fields,
    }
