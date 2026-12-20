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
