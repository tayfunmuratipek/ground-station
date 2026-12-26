"""Satellite-specific CW telemetry extraction."""

import math

from app.origamisat2_cw import (
    NORAD_ID as ORIGAMISAT2,
    extract_packets as extract_origamisat2,
)

VERSION = "0.1.0"

PARSERS = {
    ORIGAMISAT2: extract_origamisat2,
}


def attach_packet_timing(packet, text, characters):
    """Attach reception offsets only when character alignment matches."""

    if not isinstance(characters, list):
        return

    if not all(isinstance(item, dict) for item in characters):
        return

    reconstructed = "".join(
        item.get("character", "") for item in characters
    )

    if reconstructed != text or len(characters) != len(text):
        return

    start = packet["text_start"]
    end = packet["text_end"]

    if not 0 <= start < end <= len(characters):
        return

    selected = [
        item for item in characters[start:end]
        if item.get("character", "").strip()
    ]

    if not selected:
        return

    first = selected[0].get("start_seconds")
    last = selected[-1].get("end_seconds")

    if not isinstance(first, (int, float)):
        return

    if not isinstance(last, (int, float)):
        return

    if not math.isfinite(first) or not math.isfinite(last):
        return

    if not 0 <= first < last:
        return

    packet["reception_start_seconds"] = first
    packet["reception_end_seconds"] = last
    packet["timestamp_precision"] = "morse_character_estimated"


def enrich_messages(messages, norad_id, frequency=None):
    """Preserve the complete reception and attach telemetry candidates."""

    parser = PARSERS.get(norad_id)

    if parser is None and norad_id not in (68792, 68797, 68798):
        return messages

    for message in messages:

        if message.get("message_type") != "morse_candidate":
            continue

        if message.get("decode_status") != "decoded":
            continue

        metadata = message.get("metadata") or {}

        if metadata.get("decoder_approach") not in (
            "cw_continuous",
            "cw_deepcw",
        ):
            continue

        if metadata.get("continuous_recording") is not True:
            continue

        recovery = metadata.get("cw_recovery") or {}
        text = message.get("message_content")

        if not isinstance(text, str):
            continue

        if recovery.get("text") != text:
            continue

        if parser is None:
            from app.eqsl import packets as extract
            # A frame must come from a single uninterrupted decode.
            bursts = recovery.get("bursts")
            if bursts:
                packets = []
                for burst in bursts:
                    for packet in extract(norad_id, frequency, burst["text"]):
                        packet["burst_start_seconds"] = burst["start_seconds"]
                        packets.append(packet)
            else:
                packets = extract(norad_id, frequency, text)
        else:
            packets = parser(text)

        if not packets:
            continue

        for packet in packets:
            attach_packet_timing(
                packet,
                text,
                recovery.get("characters"),
            )

        metadata["cw_telemetry"] = {
            "version": VERSION,
            "norad_id": norad_id,
            "packet_count": len(packets),
            "packets": packets,
            "verified": False,
            "integrity_status": "unverified",
            "source": "received_morse",
            "recording_agreement_sufficient": (
                recovery.get("agreement_sufficient") is True
            ),
        }

        message["metadata"] = metadata

    return messages
