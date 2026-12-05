
import json

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Any


VALID_DECODE_STATUSES = {
    "decoded",
    "partial",
    "failed",
    "unsupported",
}


class MessageValidationError(ValueError):
    """Raised when a decoded message is invalid."""


def normalize_timestamp(value=None):
    if value is None:
        value = datetime.now(timezone.utc)

    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise MessageValidationError(
                "Invalid captured_at timestamp"
            ) from exc

    if not isinstance(value, datetime):
        raise MessageValidationError(
            "captured_at must be a datetime or ISO string"
        )

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc).isoformat()


def normalize_payload_hex(value):
    if value is None:
        return None

    if isinstance(value, bytes):
        return value.hex().upper()

    if not isinstance(value, str):
        raise MessageValidationError(
            "payload_hex must be bytes or a hexadecimal string"
        )

    normalized = value.replace(" ", "").replace("\n", "").replace("\t", "")

    if len(normalized) % 2 != 0:
        raise MessageValidationError(
            "payload_hex must contain an even number of hexadecimal characters"
        )

    try:
        bytes.fromhex(normalized)
    except ValueError as exc:
        raise MessageValidationError(
            "payload_hex contains invalid hexadecimal characters"
        ) from exc

    return normalized.upper()


@dataclass
class MessageRecord:
    captured_at: Any
    norad_id: int = None
    satellite_name: str = None
    frequency_hz: float = None
    signal_strength_db: float = None
    modulation: str = None
    protocol: str = None
    decoder: str = None
    decoder_version: str = None
    message_type: str = None
    message_content: str = None
    payload_hex: str = None
    decode_status: str = "decoded"
    raw_file_path: str = None
    capture_session_key: str = None
    capture_segment_id: int = None
    metadata: dict = None
    dedupe_key: str = None

    def to_dict(self):
        return asdict(self)


def normalize_message(message):
    """
    Validate and normalize a message from any decoder.

    Returns a JSON-compatible dictionary using the
    common Ground Station message format.
    """

    if isinstance(message, MessageRecord):
        message = message.to_dict()

    if not isinstance(message, dict):
        raise MessageValidationError(
            "Message must be a dictionary or MessageRecord"
        )

    allowed_fields = set(MessageRecord.__dataclass_fields__)

    unknown_fields = set(message) - allowed_fields

    if unknown_fields:
        raise MessageValidationError(
            f"Unknown message fields: {sorted(unknown_fields)}"
        )

    if "captured_at" not in message:
        raise MessageValidationError(
            "captured_at is required"
        )

    normalized = {
        field: message.get(field)
        for field in allowed_fields
    }

    normalized["captured_at"] = normalize_timestamp(
        message["captured_at"]
    )

    segment_id = normalized.get("capture_segment_id")

    if segment_id is not None:
        try:
            segment_id = int(segment_id)
        except (TypeError, ValueError) as exc:
            raise MessageValidationError(
                "capture_segment_id must be a positive integer"
            ) from exc

        if segment_id <= 0:
            raise MessageValidationError(
                "capture_segment_id must be a positive integer"
            )

        normalized["capture_segment_id"] = segment_id

    norad_id = normalized.get("norad_id")

    if norad_id is not None:
        try:
            norad_id = int(norad_id)
        except (TypeError, ValueError) as exc:
            raise MessageValidationError(
                "norad_id must be a positive integer"
            ) from exc

        if norad_id <= 0:
            raise MessageValidationError(
                "norad_id must be a positive integer"
            )

        normalized["norad_id"] = norad_id

    satellite_name = normalized.get("satellite_name")

    if satellite_name is not None:
        satellite_name = str(satellite_name).strip()

        if not satellite_name:
            satellite_name = None

        normalized["satellite_name"] = satellite_name

    if (
        normalized.get("norad_id") is None
        and normalized.get("satellite_name") is None
    ):
        raise MessageValidationError(
            "At least one of norad_id or satellite_name is required"
        )

    for field in ("frequency_hz", "signal_strength_db"):
        value = normalized.get(field)

        if value is not None:
            try:
                value = float(value)
            except (TypeError, ValueError) as exc:
                raise MessageValidationError(
                    f"{field} must be numeric"
                ) from exc

            if field == "frequency_hz" and value <= 0:
                raise MessageValidationError(
                    "frequency_hz must be positive"
                )

            normalized[field] = value

    status = str(
        normalized.get("decode_status") or "decoded"
    ).strip().lower()

    if status not in VALID_DECODE_STATUSES:
        raise MessageValidationError(
            f"Invalid decode_status: {status}"
        )

    normalized["decode_status"] = status

    normalized["payload_hex"] = normalize_payload_hex(
        normalized.get("payload_hex")
    )

    metadata = normalized.get("metadata")

    if metadata is None:
        metadata = {}

    if not isinstance(metadata, dict):
        raise MessageValidationError(
            "metadata must be a dictionary"
        )

    try:
        json.dumps(metadata, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise MessageValidationError(
            "metadata must contain JSON-compatible values"
        ) from exc

    normalized["metadata"] = metadata

    for field in (
        "satellite_name",
        "modulation",
        "protocol",
        "decoder",
        "decoder_version",
        "message_type",
        "message_content",
        "raw_file_path",
        "capture_session_key",
        "dedupe_key",
    ):
        value = normalized.get(field)

        if value is not None:
            normalized[field] = str(value)

    return normalized
