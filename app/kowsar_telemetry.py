"""Experimental KOWSAR 1.5 TinyGS F2 payload parser."""

import math
import struct


def parse(payload):
    if not isinstance(payload, bytes):
        return None

    if len(payload) < 17:
        return None

    if payload[:7] != b"TINYGS\xf2":
        return None

    if (len(payload) - 7) % 10:
        return None

    records = []
    seen = set()

    for offset in range(7, len(payload), 10):
        record = payload[offset:offset + 10]

        # msg-4498 combines the old 43 layout with two 57 subchannels.
        legacy = record[:3] == bytes.fromhex("060660") and record[4] == 0x43
        extended = record[:5] == bytes.fromhex("8806601857") and record[5] in (1, 2)
        if not (legacy or extended):
            return None

        group = record[3]
        index = record[5]
        raw = record[6:10]

        channel = f"{group:02X}/{index:02X}"
        value_hex = raw.hex().upper()

        identity = (channel, value_hex)

        item = {
            "channel": channel,
            "raw_hex": value_hex,
            "repeated": identity in seen,
        }

        seen.add(identity)

        if extended:
            item["value_candidate"] = int.from_bytes(raw, "little")
            item["encoding_candidate"] = "uint32_le"
            item["record_prefix"] = "8806601857"
        elif group in (0x15, 0x11):
            value = struct.unpack("<f", raw)[0]

            if math.isfinite(value):
                item["value_candidate"] = value
                item["encoding_candidate"] = "float32_le"

        elif group == 0x31:
            item["value_candidate"] = struct.unpack(
                "<I", raw
            )[0]

            item["encoding_candidate"] = "uint32_le"

        elif group == 0x30 and raw == bytes(4):
            item["value_candidate"] = 0
            item["encoding_candidate"] = "undetermined"

        records.append(item)

    return {
        "decoder": "kowsar_tinygs_f2",
        "decoder_version": "0.2.0",
        "interpretation_status": "experimental",
        "application_bytes": len(payload),
        "packet_type": "0xF2",
        "record_count": len(records),
        "channel_count": len({
            r["channel"] for r in records
        }),
        "records": records,
    }


def enrich_message(message):
    """Enrich verified KOWSAR LoRa messages without changing identity."""

    if (
        message.get("norad_id") != 67264
        or message.get("protocol") != "LORA"
        or message.get("decoder") != "lora"
        or message.get("message_type") != "lora_frame"
        or message.get("decode_status", "decoded") != "decoded"
    ):
        return message

    metadata = message.get("metadata")

    if not isinstance(metadata, dict):
        return message

    if metadata.get("crc_valid") is not True:
        return message

    payload_hex = message.get("payload_hex")

    if not isinstance(payload_hex, str):
        return message

    try:
        payload = bytes.fromhex(payload_hex)
    except ValueError:
        return message

    result = parse(payload)

    if result is None:
        return message

    message["metadata"] = {
        **metadata,
        "application_telemetry": result,
    }

    return message
