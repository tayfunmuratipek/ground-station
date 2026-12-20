"""Conservative FOSSASAT-2E LoRa packet interpretation."""

import re


SATELLITE_IDS = {
    "FO018": 62686,
    "FO019": 62676,
    "FO021": 64536,
    "FO022": 66779,
    "FO024": 66780,
    "FO025": 68478,
    "FO026": 69899,
}


def parse(payload):
    if not isinstance(payload, bytes):
        return None

    if len(payload) < 6:
        return None

    if not re.fullmatch(rb"FO[0-9]{3}", payload[:5]):
        return None

    identity = payload[:5].decode("ascii")
    packet_type = payload[5]

    expected_length = {
        0x03: 99,
        0x04: 16,
    }.get(packet_type)

    if expected_length is None:
        return None

    if len(payload) != expected_length:
        return None

    return {
        "decoder": "fossasat_2e",
        "decoder_version": "0.1.0",
        "interpretation_status": "experimental",
        "application_bytes": len(payload),
        "payload_identity": identity,
        "candidate_norad_id": SATELLITE_IDS.get(identity),
        "packet_type": f"0x{packet_type:02X}",
        "body_hex": payload[6:].hex().upper(),
        "science_payload_verified": False,
    }


def enrich_message(message):
    if (
        message.get("decoder") != "lora"
        or message.get("protocol") != "LORA"
        or message.get("message_type") != "lora_frame"
        or message.get("decode_status", "decoded") != "decoded"
    ):
        return message

    metadata = message.get("metadata")

    if not isinstance(metadata, dict):
        return message

    if metadata.get("crc_valid") is not True:
        return message

    try:
        payload = bytes.fromhex(message.get("payload_hex", ""))
    except (ValueError, TypeError):
        return message

    result = parse(payload)

    if result is None:
        return message

    candidate = result["candidate_norad_id"]

    if candidate is None:
        status = "unknown"
    elif candidate == message.get("norad_id"):
        status = "consistent"
    else:
        status = "mismatch"

    result["identity_status"] = status

    message["metadata"] = {
        **metadata,
        "application_telemetry": result,
    }

    if status == "mismatch":
        message["metadata"]["verified"] = False
        message["metadata"]["verification_reason"] = (
            "fossasat_payload_identity_mismatch"
        )

    return message
