"""Conservative scientific measurement calibration model."""

import math

VERSION = "0.1.0"
SCHEMA_VERSION = 1

CALIBRATION_STATES = frozenset({
    "unverified",
    "raw",
    "parser_defined",
    "documented",
    "validated",
})

QUALITY_STATES = frozenset({
    "unknown",
    "candidate_valid",
    "questionable",
    "invalid",
})


def valid_number(value):
    if type(value) not in (int, float):
        return False

    if isinstance(value, int):
        return True

    return math.isfinite(value)


def safe_number(value):
    if not valid_number(value):
        return None

    # Preserve large integers without JavaScript precision loss.
    if isinstance(value, int) and abs(value) >= 2**53:
        return str(value)

    return value


def valid_hex(value):
    if not isinstance(value, str):
        return False

    if not value or len(value) > 4096:
        return False

    if len(value) % 2:
        return False

    return all(
        char in "0123456789abcdefABCDEF"
        for char in value
    )


def measurement(
    name,
    decoded_value,
    *,
    raw_value=None,
    raw_hex=None,
    unit=None,
    category=None,
    byte_offset=None,
    calibration_status="unverified",
    calibration_source=None,
    calibration_formula=None,
    quality_status="unknown",
):
    if not isinstance(name, str) or not name:
        raise ValueError("Invalid measurement name")

    if len(name) > 192:
        raise ValueError("Measurement name too long")

    if not valid_number(decoded_value):
        raise ValueError("Invalid decoded value")

    if calibration_status not in CALIBRATION_STATES:
        raise ValueError("Unknown calibration status")

    if quality_status not in QUALITY_STATES:
        raise ValueError("Unknown quality status")

    if raw_value is not None and not valid_number(raw_value):
        raise ValueError("Invalid raw value")

    if raw_hex is not None and not valid_hex(raw_hex):
        raise ValueError("Invalid raw HEX")

    if byte_offset is not None and (
        type(byte_offset) is not int or byte_offset < 0
    ):
        raise ValueError("Invalid byte offset")

    # Higher confidence requires a separate validation workflow.
    if calibration_status in ("documented", "validated"):
        raise ValueError(
            "Independent calibration evidence required"
        )

    if calibration_status == "parser_defined":
        if not calibration_source:
            raise ValueError("Missing calibration source")

    return {
        "name": name,
        "category": category,
        "raw_value": safe_number(raw_value),
        "raw_hex": raw_hex,
        "byte_offset": byte_offset,
        "decoded_value": safe_number(decoded_value),
        "calibrated_value": None,
        "unit": unit,
        "calibration_status": calibration_status,
        "calibration_source": calibration_source,
        "calibration_formula": calibration_formula,
        "calibration_version": VERSION,
        "quality_status": quality_status,
        "science_verified": False,
    }
