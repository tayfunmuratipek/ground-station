"""Transactional reservation of independent IQ recovery segments."""

import json
import re

from datetime import datetime, timezone

from app import database


VERSION = "0.1.0"


class RecoverySegmentError(RuntimeError):
    pass


def reserve_recovery_segment(
    original_segment_id,
    original_recording_id,
    *,
    database_path=None,
):

    if (
        type(original_segment_id) is not int
        or original_segment_id <= 0
    ):
        raise RecoverySegmentError(
            "Invalid original segment identity"
        )

    if (
        not isinstance(original_recording_id, str)
        or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,128}",
            original_recording_id,
        )
        or original_recording_id.endswith("_recovered")
    ):
        raise RecoverySegmentError(
            "Invalid original recording identity"
        )

    with database.get_connection(database_path) as connection:

        connection.execute("BEGIN IMMEDIATE")

        original = connection.execute("""
            SELECT
                s.*,
                c.status AS session_status,
                c.next_retry_at AS session_next_retry_at
            FROM capture_segments s
            JOIN capture_sessions c
              ON c.session_key = s.capture_session_key
            WHERE s.id = ?
        """, (original_segment_id,)).fetchone()

        if original is None:
            raise RecoverySegmentError(
                "Original segment not found"
            )

        if original["session_status"] not in (
            "completed", "failed", "cancelled", "expired"
        ):
            raise RecoverySegmentError(
                "Original session is not terminal"
            )

        if original["session_next_retry_at"] is not None:
            raise RecoverySegmentError(
                "Original session has a pending capture retry"
            )

        if original["status"] not in (
            "completed", "failed", "cancelled"
        ):
            raise RecoverySegmentError(
                "Original segment is not terminal"
            )

        original_metadata = json.loads(
            original["metadata"]
        )

        if original_metadata.get("recovered_partial"):
            raise RecoverySegmentError(
                "Recursive recovery is not supported"
            )

        current_id = original_metadata.get("recording_id")

        if (
            current_id == original_recording_id
            and original["status"] == "completed"
        ):
            raise RecoverySegmentError(
                "Recording is already completed"
            )

        history = original_metadata.get(
            "previous_iq_attempts", []
        )

        if not isinstance(history, list):
            raise RecoverySegmentError(
                "Invalid recording history"
            )

        matching_attempts = [
            attempt
            for attempt in history
            if isinstance(attempt, dict)
            and attempt.get("recording_id")
                == original_recording_id
        ]

        if (
            current_id != original_recording_id
            and len(matching_attempts) != 1
        ):
            raise RecoverySegmentError(
                "Original recording ownership not established"
            )

        existing = connection.execute("""
            SELECT id, metadata
            FROM capture_segments
            WHERE json_extract(
                metadata, '$.recovery_original_recording_id'
            ) = ?
        """, (original_recording_id,)).fetchall()

        if existing:

            if len(existing) != 1:
                raise RecoverySegmentError(
                    "Multiple recovery reservations found"
                )

            saved = json.loads(existing[0]["metadata"])

            if (
                saved.get("original_capture_segment_id")
                != original_segment_id
            ):
                raise RecoverySegmentError(
                    "Recovery recording ownership conflict"
                )

            return existing[0]["id"]

        session_key = original["capture_session_key"]

        index = connection.execute("""
            SELECT COALESCE(MAX(segment_index), 0) + 1
            FROM capture_segments
            WHERE capture_session_key = ?
        """, (session_key,)).fetchone()[0]

        metadata = {
            "recovery_version": VERSION,
            "recovery_state": "reserved",
            "recovered_partial": True,
            "capture_complete": False,
            "original_capture_segment_id":
                original_segment_id,
            "recovery_original_recording_id":
                original_recording_id,
            "recording_id":
                f"{original_recording_id}_recovered",
            "iq_verified": False,
            "decode_dispatch_pending": False,
            "reserved_at":
                datetime.now(timezone.utc).isoformat(),
        }

        cursor = connection.execute("""
            INSERT INTO capture_segments (
                capture_session_key,
                segment_index,
                status,
                metadata
            )
            VALUES (?, ?, 'planned', ?)
        """, (
            session_key,
            index,
            json.dumps(metadata, sort_keys=True),
        ))

        return cursor.lastrowid


def finalize_recovery_segment(storage, segment_id, iq_path, manifest_path, *, database_path=None):
    """Attach an independently verified snapshot. Never reopen the original segment."""
    from app.iq_recovery_copy import create_recovery_copy
    from app.iq_recovery_manifest import read_manifest

    manifest = read_manifest(manifest_path)
    source = manifest["metadata"]
    original = source.get("capture_segment_id")
    rid = manifest["recording_id"]
    key = source.get("capture_session_key")
    if type(segment_id) is not int or type(original) is not int or not key:
        raise RecoverySegmentError("Missing recovery identity")

    def check(db):
        row = db.execute("""
            SELECT r.status,r.metadata,r.iq_file_path,o.metadata AS owner,
                   o.status AS original_status,c.status AS session_status,c.next_retry_at
            FROM capture_segments r
            JOIN capture_segments o ON o.capture_session_key=r.capture_session_key
            JOIN capture_sessions c ON c.session_key=r.capture_session_key
            WHERE r.id=? AND o.id=? AND r.capture_session_key=?
        """, (segment_id, original, key)).fetchone()
        if not row or row["session_status"] not in ("completed","failed","cancelled","expired") or row["next_retry_at"] is not None:
            raise RecoverySegmentError("Session mismatch or retry active")
        owner = json.loads(row["owner"])
        meta = json.loads(row["metadata"])
        attempts = [owner, *owner.get("previous_iq_attempts", [])]
        if (row["original_status"] not in ("completed","failed","cancelled")
                or (row["original_status"] == "completed" and owner.get("recording_id") == rid)
                or sum(a.get("recording_id") == rid for a in attempts) != 1
                or owner.get("recovery_state") is not None
                or meta.get("original_capture_segment_id") != original
                or meta.get("recovery_original_recording_id") != rid
                or meta.get("recording_id") != rid + "_recovered"
                or meta.get("recovered_partial") is not True):
            raise RecoverySegmentError("Recording ownership mismatch")
        if (row["status"], meta.get("recovery_state")) not in (
                ("planned","reserved"), ("completed","finalized")):
            raise RecoverySegmentError("Unexpected reservation state")
        return row, meta

    with database.get_connection(database_path) as db:
        row, meta = check(db)
        if row["status"] == "completed":
            return False

    # No SQLite writer lock during the potentially multi-GB copy.
    rec = create_recovery_copy(storage, iq_path, manifest_path, recovery_segment_id=segment_id)
    info = rec["metadata"]
    start = datetime.fromisoformat(manifest["started_at"]).astimezone(timezone.utc)
    if (info.get("recording_id") != rid + "_recovered"
            or info.get("original_iq_sha256") != rec["sha256"]
            or info.get("started_at") != start.isoformat()
            or info.get("capture_segment_id") != segment_id
            or info.get("original_capture_segment_id") != original
            or info.get("original_recording_id") != rid
            or info.get("sample_count") * 2 != rec["file_size_bytes"]
            or any(info.get(k) != source.get(k) for k in (
                "capture_session_key", "sample_rate_hz", "center_frequency_hz",
                "sample_format", "device_name", "gain_db", "transmitters", "norad_id"))):
        raise RecoverySegmentError("Recovered sidecar mismatch")

    with database.get_connection(database_path) as db:
        db.execute("BEGIN IMMEDIATE")
        row, meta = check(db)
        if row["status"] == "completed":
            return False
        if row["iq_file_path"] is not None:
            raise RecoverySegmentError("Reservation already owns a file")
        meta.update(recovery_state="finalized", iq_verified=True,
                    iq_sha256=rec["sha256"], iq_metadata_file_path=rec["metadata_file_path"],
                    sample_count=info["sample_count"], actual_end_time=None,
                    sample_duration_seconds=info["sample_duration_seconds"],
                    capture_complete=False, rf_signal_verified=False,
                    original_checksum_verified=False,
                    decode_dispatch_pending=bool(info.get("transmitters")))
        db.execute("""
            UPDATE capture_segments SET status='completed', started_at=?, ended_at=NULL,
                sample_rate_hz=?, center_frequency_hz=?, device_name=?, gain_db=?,
                iq_file_path=?, file_size_bytes=?, metadata=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
        """, (start.isoformat(), info["sample_rate_hz"], info["center_frequency_hz"],
              info.get("device_name"), info.get("gain_db"), rec["iq_file_path"],
              rec["file_size_bytes"], json.dumps(meta, sort_keys=True), segment_id))
    return True



def cleanup_finalized_partial(storage, manifest_path):
    """Remove redundant partial IQ only after verified recovery."""
    import hashlib
    import logging
    from pathlib import Path
    from app.iq_recovery_manifest import read_manifest

    logger = logging.getLogger(__name__)

    try:
        root = Path(storage.base_dir).resolve()
        manifest_path = Path(manifest_path)

        if (manifest_path.is_symlink()
                or not manifest_path.resolve().is_relative_to(root)):
            return False

        manifest = read_manifest(manifest_path)
        source = manifest["metadata"]
        rid = manifest["recording_id"]
        stem = manifest_path.name.removesuffix(".recovery.json")

        if stem != "capture_" + rid:
            return False

        partial = manifest_path.with_name(stem + ".iq.partial")
        recovered = manifest_path.with_name(stem + "_recovered.iq")

        if (not partial.is_file() or partial.is_symlink()
                or not recovered.is_file() or recovered.is_symlink()
                or not partial.resolve().is_relative_to(root)
                or not recovered.resolve().is_relative_to(root)):
            return False

        with database.get_connection() as db:
            rows = db.execute("""
                SELECT r.id,r.metadata,r.file_size_bytes
                FROM capture_segments r
                JOIN capture_segments o
                  ON o.id=?
                 AND o.capture_session_key=r.capture_session_key
                JOIN capture_sessions c
                  ON c.session_key=r.capture_session_key
                WHERE r.status='completed'
                  AND r.capture_session_key=?
                  AND r.iq_file_path=?
                  AND json_extract(r.metadata,'$.recovery_state')='finalized'
                  AND json_extract(r.metadata,'$.iq_verified')=1
                  AND json_extract(r.metadata,'$.original_capture_segment_id')=o.id
                  AND json_extract(r.metadata,'$.recovery_original_recording_id')=?
                  AND o.status IN ('completed','failed','cancelled')
                  AND c.status IN ('completed','failed','cancelled','expired')
                  AND c.next_retry_at IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM capture_segments x
                      WHERE x.iq_file_path=?
                  )
            """, (
                source["capture_segment_id"],
                source["capture_session_key"],
                str(recovered.resolve()),
                rid,
                str(partial.resolve()),
            )).fetchall()

        if len(rows) != 1:
            return False

        row = rows[0]
        meta = json.loads(row["metadata"])

        before = partial.stat()

        if before.st_size != row["file_size_bytes"]:
            return False

        verified = storage.read_recording(str(recovered))
        info = verified["metadata"]

        if (verified["sha256"] != meta.get("iq_sha256")
                or verified["file_size_bytes"] != before.st_size
                or info.get("capture_segment_id") != row["id"]
                or info.get("original_recording_id") != rid):
            return False

        digest = hashlib.sha256()

        with partial.open("rb") as f:
            while chunk := f.read(1024 * 1024):
                digest.update(chunk)

        if digest.hexdigest() != verified["sha256"]:
            return False

        with database.get_connection() as db:
            db.execute("BEGIN IMMEDIATE")

            current = db.execute("""
                SELECT 1 FROM capture_segments
                WHERE id=? AND iq_file_path=?
                  AND status='completed'
                  AND json_extract(metadata,'$.recovery_state')='finalized'
                  AND json_extract(metadata,'$.iq_sha256')=?
            """, (
                row["id"],
                str(recovered.resolve()),
                verified["sha256"],
            )).fetchone()

            referenced = db.execute("""
                SELECT 1 FROM capture_segments
                WHERE iq_file_path=?
            """, (str(partial.resolve()),)).fetchone()

            after = partial.stat()

            if (not current or referenced or not recovered.is_file()
                    or before.st_ino != after.st_ino
                    or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns):
                return False

            partial.unlink()

        logger.info("Removed verified redundant partial IQ: %s", partial)
        return True

    except Exception as exc:
        logger.warning("Partial IQ cleanup deferred: %s", exc)
        return False


def recover_one_interrupted(storage, stop_event=None):
    """Bound each worker sweep to one copy and avoid busy receiver windows."""
    import logging
    from app.iq_recovery_manifest import read_manifest

    if database.meteor_capture_guard():
        return False
    with database.get_connection() as db:
        busy = db.execute("""
            SELECT 1 FROM capture_sessions WHERE status='capturing'
              OR (status IN ('planned','waiting') AND
                  julianday(planned_start_at)<=julianday('now','+180 seconds')
                  AND julianday(planned_end_at)>julianday('now'))
            LIMIT 1
        """).fetchone()
        if busy:
            return False
        done = {r[0] for r in db.execute("""
            SELECT json_extract(metadata,'$.recovery_original_recording_id')
            FROM capture_segments WHERE json_extract(metadata,'$.recovery_state')='finalized'
        """)}

    for path in storage.base_dir.rglob("capture_*.recovery.json"):
        if stop_event is not None and stop_event.is_set():
            break
        stem = path.name.removesuffix(".recovery.json")
        rid = stem.removeprefix("capture_")
        if rid.endswith("_recovered") or path.is_symlink():
            continue

        if rid in done:
            if cleanup_finalized_partial(storage, path):
                return True
            continue
        if path.with_name(stem + ".json").exists():
            continue
        iq = path.with_name(stem + ".iq.partial")
        if not iq.exists():
            iq = path.with_name(stem + ".iq")
        if not iq.is_file() or iq.is_symlink() or not iq.stat().st_size:
            continue
        try:
            manifest = read_manifest(path)
            data = manifest["metadata"]
            if (manifest["recording_id"] != rid or not data.get("transmitters")
                    or not data.get("capture_session_key") or data.get("recovered_partial")):
                continue
            sid = reserve_recovery_segment(data["capture_segment_id"], rid)
            finalized = finalize_recovery_segment(storage, sid, iq, path)
            if finalized:
                cleanup_finalized_partial(storage, path)
            return finalized
        except Exception as exc:
            logging.getLogger(__name__).warning("IQ recovery deferred for %s: %s", rid, exc)
    return False
