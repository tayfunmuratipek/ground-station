"""Conservative protocol-level payload interpretation."""

from app.ax25_telemetry import information


def parse_ax25(frame):
    info = information(frame)

    if info is None:
        return {
            "protocol": "AX25",
            "structure_valid": False,
            "reason": "Invalid AX25 address structure",
        }

    addresses = []
    offset = 0

    while offset + 7 <= len(frame):
        address = frame[offset:offset + 7]

        callsign = bytes(
            value >> 1 for value in address[:6]
        ).decode("ascii").strip()

        addresses.append({
            "callsign": callsign,
            "ssid": (address[6] >> 1) & 15,
        })

        offset += 7

        if address[6] & 1:
            break

    if len(addresses) < 2:
        return {
            "protocol": "AX25",
            "structure_valid": False,
            "reason": "Missing source or destination",
        }

    control = info[0]

    result = {
        "protocol": "AX25",
        "structure_valid": True,
        "destination": addresses[0],
        "source": addresses[1],
        "digipeaters": addresses[2:],
        "control": f"0x{control:02X}",
        "address_bytes": offset,
        "frame_bytes": len(frame),
    }

    if control & 0xEF == 0x03:
        result["frame_type"] = "UI"

        if len(info) < 2:
            result["structure_valid"] = False
            result["reason"] = "Missing UI protocol identifier"
            return result

        pid = info[1]
        body = info[2:]

        result.update({
            "pid": f"0x{pid:02X}",
            "header_bytes": offset + 2,
            "information_bytes": len(body),
            "information_hex": body.hex().upper(),
            "content_type": "binary",
        })

        text = body.rstrip(b"\x00")

        if pid == 0xF0 and text and all(
            32 <= value <= 126 or value in (9, 10, 13)
            for value in text
        ):
            result["content_type"] = "text"
            result["decoded_text"] = text.decode("ascii")

    elif control & 1 == 0:
        result["frame_type"] = "I"
    elif control & 3 == 1:
        result["frame_type"] = "S"
    else:
        result["frame_type"] = "U"

    return result


def enrich_protocol(messages, protocol):
    if str(protocol).upper() != "AX25":
        return

    for message in messages:
        payload = message.get("payload_hex")

        if not payload:
            continue

        try:
            frame = bytes.fromhex(payload)
        except (ValueError, TypeError):
            continue

        result = parse_ax25(frame)

        message.setdefault("metadata", {})[
            "protocol_analysis"
        ] = result
