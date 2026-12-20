"""Create verified decoder-compatible copies of interrupted IQ."""

import hashlib
import os
import tempfile

from pathlib import Path
from datetime import datetime, timezone

from app.iq_partial_recovery import (
    inspect_partial,
    file_identity,
    PartialIQRecoveryError,
)


VERSION = "0.1.0"


def create_recovery_copy(
    storage,
    iq_path,
    manifest_path,
    *,
    recovery_segment_id=None,
):

    if recovery_segment_id is not None and (
        type(recovery_segment_id) is not int
        or recovery_segment_id <= 0
    ):
        raise PartialIQRecoveryError(
            "Invalid recovery segment identity"
        )

    iq_path = Path(iq_path)
    manifest_path = Path(manifest_path)

    root = storage.base_dir.resolve()

    for path in (iq_path, manifest_path):
        if not path.resolve().is_relative_to(root):
            raise PartialIQRecoveryError(
                "Recovery source outside storage root"
            )

    with storage.volume.lock(storage.base_dir):

        result = inspect_partial(iq_path, manifest_path)

        recording_id = result["recording_id"]
        recovered_id = f"{recording_id}_recovered"

        metadata = dict(result["metadata"])

        original_segment_id = metadata.pop(
            "capture_segment_id", None
        )

        metadata["original_capture_segment_id"] = (
            original_segment_id
        )

        if recovery_segment_id is not None:

            if recovery_segment_id == original_segment_id:
                raise PartialIQRecoveryError(
                    "Recovery cannot reuse original segment"
                )

            metadata["capture_segment_id"] = recovery_segment_id


        metadata.update({
            "recovered_partial": True,
            "capture_complete": False,
            "original_recording_id": recording_id,
            "original_iq_sha256": result["sha256"],
            "original_checksum_verified": False,
            "rf_signal_verified": False,
            "sample_count": result["sample_count"],
            "sample_duration_seconds":
                result["sample_duration_seconds"],
            "actual_end_time": None,
            "recovery_version": VERSION,
            "recovery_source_iq_path":
                result["source_iq_path"],
            "recovery_source_manifest_path":
                result["source_manifest_path"],
        })

        started_at = datetime.fromisoformat(
            result["started_at"]
        )

        directory = storage._recording_directory(
            metadata, started_at
        )

        final_path = directory / (
            f"capture_{recovered_id}.iq"
        )

        if final_path.exists():

            existing = storage.read_recording(final_path)
            saved = existing["metadata"]

            if (
                existing["sha256"] != result["sha256"]
                or saved.get("original_recording_id")
                    != recording_id
                or saved.get("capture_segment_id")
                    != recovery_segment_id
                or saved.get("original_capture_segment_id")
                    != original_segment_id
                or saved.get("recovered_partial") is not True
                or saved.get("capture_complete") is not False
                or saved.get("started_at")
                    != started_at.astimezone(
                        timezone.utc
                    ).isoformat()
            ):
                raise PartialIQRecoveryError(
                    "Existing recovery copy does not match"
                )

            return existing

        existing_bytes = storage._completed_storage_bytes()

        storage._check_storage_capacity(
            result["file_size_bytes"],
            existing_bytes,
        )

        # Stage an independent snapshot before handing
        # the data to the existing IQStorage writer.

        digest = hashlib.sha256()
        total = 0

        with tempfile.TemporaryFile(dir=directory) as snapshot:

            flags = os.O_RDONLY | os.O_NOFOLLOW

            with os.fdopen(
                os.open(iq_path, flags), "rb"
            ) as source:

                identity = file_identity(
                    os.fstat(source.fileno())
                )

                while True:

                    chunk = source.read(storage.chunk_size)

                    if not chunk:
                        break

                    snapshot.write(chunk)
                    digest.update(chunk)
                    total += len(chunk)

                if (
                    file_identity(
                        os.fstat(source.fileno())
                    ) != identity
                    or file_identity(iq_path.lstat())
                        != identity
                ):
                    raise PartialIQRecoveryError(
                        "Source changed during recovery"
                    )

            if (
                total != result["file_size_bytes"]
                or digest.hexdigest() != result["sha256"]
            ):
                raise PartialIQRecoveryError(
                    "Recovery snapshot checksum mismatch"
                )

            storage._check_storage_capacity(
                total,
                existing_bytes,
            )

            snapshot.seek(0)

            def chunks():
                while True:
                    chunk = snapshot.read(storage.chunk_size)
                    if not chunk:
                        break
                    yield chunk

            # The storage volume lock is already held.
            # Do not acquire a second lock here.

            recording = storage._write_recording(
                chunks(),
                metadata,
                started_at,
                recovered_id,
                os.stat(directory).st_dev,
            )

        verified = storage.read_recording(
            recording["iq_file_path"]
        )

        if verified["sha256"] != result["sha256"]:
            raise PartialIQRecoveryError(
                "Recovered IQ checksum mismatch"
            )

        return verified
