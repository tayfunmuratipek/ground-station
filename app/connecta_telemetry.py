"""Experimental CONNECTA T1.2 application payload decoder."""

from datetime import datetime, timezone


def uint16(data, offset):
    return int.from_bytes(data[offset:offset+2], "little")


def uint32(data, offset):
    return int.from_bytes(data[offset:offset+4], "little")


def timestamp(data, offset):
    value = uint32(data, offset)

    if not 1577836800 <= value <= 1893456000:
        return None

    return datetime.fromtimestamp(
        value, timezone.utc
    ).isoformat()


def parse(data):
    if len(data) != 77:
        return None

    if data[:4] != bytes.fromhex("01008704"):
        return None

    if data[6:8] != bytes.fromhex("0103"):
        return None

    subtype = data[8]

    if subtype not in (0, 1, 2):
        return None

    if any(data[9:16]):
        return None

    identifier = uint16(data, 16)

    if identifier != {0: 80, 1: 93, 2: 73}[subtype]:
        return None

    result = {
        "decoder": "connecta_t1_2",
        "decoder_version": "0.1.0",
        "interpretation_status": "experimental",
        "application_bytes": len(data),
        "sequence_candidate": uint16(data, 4),
        "subtype_candidate": subtype,
        "identifier_raw": identifier,
        "uninterpreted_data_hex": data[18:].hex().upper(),
    }

    if subtype == 0:
        result["timestamp_candidate"] = timestamp(data, 46)
        result["event_timestamp_candidate"] = timestamp(data, 50)

    elif subtype == 1:
        result["timestamp_candidate"] = timestamp(data, 18)

    return result
