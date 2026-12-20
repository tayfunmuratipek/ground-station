"""Persistent identity for interrupted IQ recordings."""

import json
import os
from pathlib import Path
from datetime import datetime, timezone

SCHEMA_VERSION = 1


def write_manifest(path, recording_id, metadata, started_at):
    path = Path(path)

    if not recording_id:
        raise ValueError("Missing recording identity")

    if not isinstance(metadata, dict):
        raise ValueError("Invalid recording metadata")

    if started_at.tzinfo is None:
        raise ValueError("Recording time must be timezone aware")

    document = {
        "schema_version": SCHEMA_VERSION,
        "recording_id": recording_id,
        "started_at": started_at.isoformat(),
        "manifest_created_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "metadata": metadata,
        "recording_status": "started",
        "iq_verified": False,
    }

    encoded = json.dumps(
        document,
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
    ).encode("utf-8")

    temporary = path.with_name(path.name + ".tmp")

    with temporary.open("xb") as output:
        output.write(encoded)
        output.flush()
        os.fsync(output.fileno())

    os.link(temporary, path)
    temporary.unlink()

    directory_fd = os.open(path.parent, os.O_RDONLY)

    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)

    return document


def read_manifest(path):
    path = Path(path)

    with path.open("r", encoding="utf-8") as source:
        document = json.load(source)

    if document.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unsupported recovery schema")

    if not document.get("recording_id"):
        raise ValueError("Missing recording identity")

    if not isinstance(document.get("metadata"), dict):
        raise ValueError("Invalid recovery metadata")

    started_at = datetime.fromisoformat(
        document["started_at"]
    )

    if started_at.tzinfo is None:
        raise ValueError("Invalid recording time")

    return document
