"""Recover validated media for previously published receptions."""

import base64
import json
import re

from app.public_export import public_message
from app.message_verification import classify


MEDIA_FIELDS = (
    "media",
    "telemetry",
    "image_product",
    "image_optimization",
)


def recover_media(row, published):
    """Return validated missing media and its bytes, or None."""
    from app.public_publish import publication_attachment

    if published.get("media"):
        return None

    if row["decode_status"] != "decoded":
        return None

    if published.get("id") != f"msg-{row['id']}":
        return None

    try:
        metadata = json.loads(row["metadata"])

        if not isinstance(metadata, dict):
            return None

        candidate = dict(row)
        candidate["metadata"] = metadata

        if classify(candidate)["publication_status"] in (
            "technical_only", "unverified_eligible", "raw_transport_eligible"
        ):
            return None

        verification = metadata.get("verification") or {}

        if verification.get("publication_status") in (
            "technical_only", "unverified_eligible", "raw_transport_eligible"
        ):
            return None

        blob = metadata.get("satellite_media")

        if not isinstance(blob, str):
            return None

        fresh = public_message(row, False)

        if fresh.get("id") != published.get("id"):
            return None

        if fresh.get("received_at") != published.get("received_at"):
            return None

        if fresh.get("telemetry", {}).get("type") != "satellite_media":
            return None

        if not fresh.get("media"):
            return None

        data = base64.b64decode(blob, validate=True)

        item = publication_attachment(data, fresh)

        if fresh["media"] != [item]:
            return None

        if not re.fullmatch(
            r"media/[a-f0-9]{64}\.(png|jpe?g)",
            item["path"],
        ):
            return None

        limit = (
            8 if published.get("protocol") == "LRPT" else 4
        ) * 1024**2

        if not 0 < len(data) <= limit:
            return None

        fields = {
            key: fresh[key]
            for key in MEDIA_FIELDS
            if key in fresh
        }

        return fields, data

    except (ValueError, TypeError, KeyError, AttributeError):
        return None
