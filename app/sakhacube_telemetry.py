"""Experimental SAKHACUBE-CHOLBON gamma spectrometer telemetry."""

import struct

VERSION = "0.1.0"
NORAD_ID = 67290
MESSAGE_ID = 0x1033
SENDER_ID = 28
AX25_HEADER_SIZE = 16
USP_HEADER_SIZE = 8
GAMMA_BODY_SIZE = 149


def parse_body(data):
    if not isinstance(data, bytes):
        return None

    if len(data) != GAMMA_BODY_SIZE:
        return None

    fields = []
    offset = 0

    def read(name, size, category, unit=None, signed=False):
        nonlocal offset

        raw = data[offset:offset + size]

        if len(raw) != size:
            raise ValueError("Truncated gamma field")

        value = int.from_bytes(raw, "little", signed=signed)

        fields.append({
            "name": name,
            "value": value,
            "unit": unit,
            "category": category,
            "byte_offset": offset,
            "raw_hex": raw.hex().upper(),
        })

        offset += size
        return value

    flags = read("flags", 1, "status")
    interval = read("interval_ms", 4, "timing", "ms")
    counts = read("counts", 3, "radiation", "count")
    read("triggers", 3, "radiation", "count")
    bands = read("n_bands", 1, "radiation")

    if bands > 8:
        return None

    for index in range(8):
        read(
            f"band_{index}_counts",
            3,
            "radiation",
            "count"
        )
        fields[-1]["band_active"] = index < bands

    for name in ("hv", "amp", "sipm", "mcu"):
        raw = read(
            f"{name}_temperature_raw",
            2,
            "temperature",
            signed=True
        )

        fields.append({
            "name": f"{name}_temperature",
            "value": raw * 0.1,
            "unit": "degC",
            "category": "temperature",
            "derived": True,
            "calibration_source": "Kaitai SbcBeacon",
        })

    read("vbias_raw", 2, "instrument")

    for name in ("hv", "amp", "det"):
        read(f"pot_{name}", 1, "instrument")

    read("rest_mv_raw", 2, "instrument")
    read("rest_noise_raw", 1, "instrument")
    read("baseline_cps", 2, "radiation", "count/s")

    read("product_id", 2, "instrument")
    read("product_len", 2, "instrument")
    read("product_age_ms", 4, "timing", "ms")

    for axis in ("xn", "xp", "yn", "yp", "zn", "zp"):
        read(f"light_{axis}_raw", 2, "light")

    read("below_threshold", 3, "radiation", "count")
    read("pileup", 3, "radiation", "count")
    live = read("live_ms", 4, "timing", "ms")

    for name in (
        "triggers",
        "accepted",
        "below_threshold",
        "pileup",
        "busy",
        "live_ms",
    ):
        read(f"stat_{name}", 4, "instrument")

    for index in range(8):
        read(f"stat_edge_delay_{index}", 4, "instrument")

    read("tlm_uptime_raw", 4, "timing")
    read("tlm_flags", 1, "status")
    read("tlm_total_counts", 4, "radiation", "count")

    if offset != len(data):
        return None

    status = {
        "sensing": bool(flags & 0x01),
        "event": bool(flags & 0x02),
        "product_ready": bool(flags & 0x04),
        "saturated": bool(flags & 0x08),
        "drift_step": bool(flags & 0x10),
        "diag_mode": bool(flags & 0x20),
        "frozen": bool(flags & 0x40),
        "hv_trip": bool(flags & 0x80),
    }

    quality_reasons = []

    if not status["sensing"]:
        quality_reasons.append("not_sensing")

    for flag in (
        "saturated",
        "diag_mode",
        "frozen",
        "hv_trip",
        "drift_step",
    ):
        if status[flag]:
            quality_reasons.append(flag)

    if not 0 < live <= interval:
        quality_reasons.append("invalid_measurement_duration")

    if not quality_reasons:
        fields.append({
            "name": "gamma_count_rate_candidate",
            "value": counts * 1000.0 / live,
            "unit": "count/s",
            "category": "radiation",
            "derived": True,
        })

    return {
        "decoder": "sakhacube_gamma",
        "version": VERSION,
        "interpretation_status": "experimental",
        "packet_type": "USP_0x1033",
        "application_bytes": len(data),
        "science_payload_verified": False,
        "measurement_time_status": "unverified",
        "calibration_status": "partial",
        "instrument_status": status,
        "measurement_quality": (
            "candidate_valid"
            if not quality_reasons
            else "questionable"
        ),
        "quality_reasons": quality_reasons,
        "numeric_fields": fields,
    }


def parse(data):
    if not isinstance(data, bytes):
        return None

    if not 24 <= len(data) <= 2048:
        return None

    # Fixed two-address AX.25 header.
    if data[6] & 1 or not data[13] & 1:
        return None

    if data[14:16] != b"\x03\xf0":
        return None

    for start in (0, 7):
        callsign = data[start:start + 6]

        if any(value & 1 for value in callsign):
            return None

        text = bytes(value >> 1 for value in callsign)

        if not text.strip():
            return None

        if any(
            value not in b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 "
            for value in text
        ):
            return None

    offset = AX25_HEADER_SIZE
    results = []

    while offset < len(data):
        if len(data) - offset < USP_HEADER_SIZE:
            return None

        msgid, sender, receiver, length = struct.unpack_from(
            "<HHHH", data, offset
        )

        offset += USP_HEADER_SIZE
        end = offset + length

        if end > len(data):
            return None

        if msgid == MESSAGE_ID and sender == SENDER_ID:
            result = parse_body(data[offset:end])

            if result is None:
                return None

            result["sender_id"] = sender
            result["receiver_id"] = receiver
            results.append(result)

        offset = end

    # Do not silently merge multiple measurement intervals.
    if len(results) != 1:
        return None

    return results[0]
