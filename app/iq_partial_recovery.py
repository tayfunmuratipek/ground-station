"""Read-only validation of interrupted CI8 recordings."""

import hashlib
import math
import os
import re
import stat

from pathlib import Path
from datetime import datetime, timezone

from app.iq_recovery_manifest import read_manifest


VERSION = "0.1.0"


class PartialIQRecoveryError(RuntimeError):
    pass


def file_identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def inspect_partial(
    iq_path,
    manifest_path,
    *,
    chunk_size=1024 * 1024,
):

    iq_path = Path(iq_path)
    manifest_path = Path(manifest_path)

    if type(chunk_size) is not int or chunk_size <= 0:
        raise PartialIQRecoveryError("Invalid chunk size")

    if iq_path.is_symlink() or manifest_path.is_symlink():
        raise PartialIQRecoveryError("Symbolic links are not supported")

    manifest = read_manifest(manifest_path)
    recording_id = manifest["recording_id"]

    if not isinstance(recording_id, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]+", recording_id
    ):
        raise PartialIQRecoveryError("Invalid recording identity")

    partial_name = f"capture_{recording_id}.iq.partial"
    final_name = f"capture_{recording_id}.iq"

    if iq_path.name not in (partial_name, final_name):
        raise PartialIQRecoveryError("IQ recording identity mismatch")

    final_metadata = iq_path.parent / f"capture_{recording_id}.json"

    if final_metadata.exists() or final_metadata.is_symlink():
        raise PartialIQRecoveryError(
            "Recording already has finalized metadata"
        )

    competing_name = (
        partial_name if iq_path.name == final_name else final_name
    )

    competing_path = iq_path.parent / competing_name

    if competing_path.exists() or competing_path.is_symlink():
        raise PartialIQRecoveryError(
            "Ambiguous interrupted recording"
        )

    if manifest_path.name != f"capture_{recording_id}.recovery.json":
        raise PartialIQRecoveryError("Manifest identity mismatch")

    if iq_path.parent.resolve() != manifest_path.parent.resolve():
        raise PartialIQRecoveryError("Manifest directory mismatch")

    metadata = manifest["metadata"]

    if metadata.get("sample_format") != "ci8_interleaved":
        raise PartialIQRecoveryError("Unsupported sample format")

    rate = metadata.get("sample_rate_hz")
    frequency = metadata.get("center_frequency_hz")

    if type(rate) is not int or rate <= 0:
        raise PartialIQRecoveryError("Invalid sample rate")

    if (
        type(frequency) not in (int, float)
        or not math.isfinite(frequency)
        or frequency <= 0
    ):
        raise PartialIQRecoveryError("Invalid center frequency")

    digest = hashlib.sha256()
    total_bytes = 0

    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

    with os.fdopen(os.open(iq_path, flags), "rb") as source:

        initial = os.fstat(source.fileno())

        if not stat.S_ISREG(initial.st_mode):
            raise PartialIQRecoveryError("IQ source is not a regular file")

        if initial.st_size <= 0:
            raise PartialIQRecoveryError("Empty IQ recording")

        if initial.st_size % 2:
            raise PartialIQRecoveryError("Incomplete CI8 sample pair")

        identity = file_identity(initial)

        while True:
            chunk = source.read(chunk_size)

            if not chunk:
                break

            digest.update(chunk)
            total_bytes += len(chunk)

        if (
            file_identity(os.fstat(source.fileno())) != identity
            or file_identity(iq_path.lstat()) != identity
            or total_bytes != initial.st_size
        ):
            raise PartialIQRecoveryError(
                "IQ recording changed during validation"
            )

    sample_count = total_bytes // 2

    return {
        "recovery_version": VERSION,
        "recording_id": recording_id,
        "source_iq_path": str(iq_path.resolve()),
        "source_manifest_path": str(manifest_path.resolve()),
        "file_size_bytes": total_bytes,
        "sha256": digest.hexdigest(),
        "sample_count": sample_count,
        "sample_rate_hz": rate,
        "center_frequency_hz": frequency,
        "sample_duration_seconds": sample_count / rate,
        "started_at": manifest["started_at"],
        "actual_end_time": None,
        "validated_at": datetime.now(timezone.utc).isoformat(),
        "capture_complete": False,
        "recovered_partial": True,
        "sample_alignment_valid": True,
        "original_checksum_verified": False,
        "rf_signal_verified": False,
        "metadata": metadata,
    }
