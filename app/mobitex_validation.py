"""Validate standard Mobitex output from gr-tnc_nx."""


def inspect_frame(payload):
    """Inspect the decoder-reported block CRC error mask."""
    if len(payload) < 26:
        return None

    blocks = payload[1]

    if not 1 <= blocks <= 20:
        return None

    if len(payload) != 2 + blocks * 18 + 6:
        return None

    if payload[-6] != 0xAA or payload[-1] != 0xBB:
        return None

    mask = int.from_bytes(payload[-5:-1], "little")
    allowed_mask = (1 << blocks) - 1

    if mask & ~allowed_mask:
        return None

    failed = mask.bit_count()

    return {
        "format": "tnc_nx_standard_mobitex",
        "block_count": blocks,
        "valid_blocks": blocks - failed,
        "failed_blocks": failed,
        "error_mask": mask,
        "crc_source": "decoder_reported_block_mask",
        "valid_block_indices": [
            i for i in range(blocks)
            if not mask & (1 << i)
        ],
    }


def filter_messages(messages, counts):
    accepted = []

    for message in messages:
        try:
            payload = bytes.fromhex(message["payload_hex"])
        except (ValueError, TypeError, KeyError):
            payload = b""

        result = inspect_frame(payload)

        if result is None:
            counts["mobitex_invalid_structure"] = (
                counts.get("mobitex_invalid_structure", 0) + 1
            )
            continue

        if result["valid_blocks"] == 0:
            counts["mobitex_all_blocks_failed"] = (
                counts.get("mobitex_all_blocks_failed", 0) + 1
            )
            continue

        meta = message.setdefault("metadata", {})
        meta["mobitex_analysis"] = result

        if result["failed_blocks"]:
            counts["mobitex_partial"] = (
                counts.get("mobitex_partial", 0) + 1
            )
            meta["crc_valid"] = False
            meta["verified"] = False
            message["decode_status"] = "partial"
        else:
            counts["mobitex_crc_valid"] = (
                counts.get("mobitex_crc_valid", 0) + 1
            )
            meta["crc_valid"] = True

        accepted.append(message)

    return accepted
