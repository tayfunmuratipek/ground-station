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


def parse_short(data):
    length = len(data)

    if length not in (19, 25, 26, 40):
        return None

    if data[:2] != bytes.fromhex("0101"):
        return None

    result = {
        "decoder": "connecta_t1_2",
        "decoder_version": "0.3.0",
        "interpretation_status": "experimental",
        "application_bytes": length,
        "packet_type": f"CONNECTA-{length}",
        "numeric_fields": [],
        "uninterpreted_data_hex": data.hex().upper(),
    }

    fields = result["numeric_fields"]

    def field(name, offset, size=1, signed=False):
        raw = data[offset:offset+size]
        fields.append({
            "name": name,
            "offset": offset,
            "raw_hex": raw.hex().upper(),
            "value": int.from_bytes(
                raw, "little", signed=signed
            ),
        })

    if length == 19:
        if any(data[2:17]):
            return None

    elif length in (25, 26):
        extra = length - 25

        if extra and data[2] != 0x13:
            return None

        if any(data[2+extra:7+extra]):
            return None

        if data[7+extra] != 0x78:
            return None

        if data[15+extra:23+extra] != bytes.fromhex(
            "FF0955010F000101"
        ):
            return None

        if extra:
            field("Additional header byte", 2)

        for index in range(7):
            field(
                f"Signed value candidate {index+1}",
                8+extra+index,
                signed=True,
            )

    elif length == 40:
        if any(data[2:5]):
            return None

        if data[6:8] != bytes.fromhex("0002"):
            return None

        if any(data[8:17]) or any(data[28:33]):
            return None

        result["sequence_candidate"] = data[5]

        for offset in range(17, 28):
            field(f"Raw value at offset {offset}", offset)

        for offset in range(33, 38):
            field(f"Raw value at offset {offset}", offset)

    field("Final UInt16 candidate", length-2, size=2)

    return result


def parse_text(data):
    if not 8 <= len(data) <= 256:
        return None

    text = data.rstrip(bytes([0]))

    if not text or any(b < 32 or b > 126 for b in text):
        return None

    if not any(
        65 <= b <= 90 or 97 <= b <= 122
        for b in text
    ):
        return None

    return {
        "decoder": "connecta_t1_2",
        "decoder_version": "0.3.0",
        "interpretation_status": "text_decoded",
        "application_bytes": len(data),
        "packet_type": "CONNECTA-TEXT",
        "decoded_text": text.decode("ascii"),
        "science_payload_verified": False,
    }


def counter_field(data, offset, name):
    return {
        "name": name,
        "offset": offset,
        "raw_hex": data[offset:offset+4].hex().upper(),
        "value": uint32(data, offset),
    }


def parse(data):
    text = parse_text(data)
    if text is not None:
        return text

    if len(data) in (19, 25, 26, 40):
        return parse_short(data)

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
        "decoder_version": "0.3.0",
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

        result["numeric_fields"] = [
            counter_field(data, 22, "Counter A candidate"),
            counter_field(data, 26, "Counter B candidate"),
        ]

    elif subtype == 1:
        result["timestamp_candidate"] = timestamp(data, 18)

        uptime = uint32(data, 22)

        result["uptime_seconds_candidate"] = uptime

        result["numeric_fields"] = [
            counter_field(data, 22, "Uptime candidate (seconds)")
        ]

        if result["timestamp_candidate"]:
            start = uint32(data, 18) - uptime

            if 1577836800 <= start <= 1893456000:
                result["boot_timestamp_candidate"] = (
                    datetime.fromtimestamp(
                        start, timezone.utc
                    ).isoformat()
                )

    elif subtype == 2:
        result["numeric_fields"] = [
            counter_field(data, 30, "Counter candidate")
        ]

    return result
