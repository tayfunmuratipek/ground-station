"""Recover FUNcube Whole Orbit telemetry from persisted receptions."""

import json
import subprocess
from pathlib import Path

NORAD_ID = 39444
MAX_FRAMES = 256


class RecoveryWorkerError(RuntimeError):
    """Temporary recovery failure, not a confirmed data conflict."""


WORKER = Path(__file__).with_name(
    "telemetry_worker.py"
).resolve()


def recover(connection, session_key, sequence):
    if not session_key:
        return None

    if type(sequence) is not int:
        return None

    if not 0 <= sequence < 2**24:
        return None

    return recover_rows(
        source_rows(connection, session_key, sequence),
        sequence,
    )


def source_rows(connection, session_key, sequence):
    return connection.execute("""
        SELECT id, payload_hex, captured_at
        FROM messages
        WHERE norad_id = ?
          AND capture_session_key = ?
          AND decode_status = 'decoded'
          AND LENGTH(payload_hex) = 512
          AND json_valid(metadata)
          AND json_extract(metadata, '$.verified') IS NOT 0
          AND json_extract(metadata, '$.crc_ok') IS NOT 0
          AND json_extract(metadata, '$.crc_valid') IS NOT 0
          AND json_extract(
              metadata,
              '$.application_telemetry.decoder'
          ) = 'funcube_1'
          AND json_extract(
              metadata,
              '$.application_telemetry.sequence_candidate'
          ) = ?
          AND json_extract(
              metadata,
              '$.application_telemetry.packet_type'
          ) IN (
              'WO1', 'WO2', 'WO3', 'WO4',
              'WO5', 'WO6', 'WO7', 'WO8',
              'WO9', 'WO10', 'WO11', 'WO12'
          )
        ORDER BY captured_at, id
        LIMIT ?
    """, (
        NORAD_ID,
        session_key,
        sequence,
        MAX_FRAMES + 1,
    )).fetchall()



def recover_rows(rows, sequence):
    if not rows or len(rows) > MAX_FRAMES:
        return None

    try:
        run = subprocess.run(
            [
                "/usr/bin/python3",
                "-I",
                str(WORKER),
                "gr",
                "funcube_whole_orbit",
            ],
            input=json.dumps([row[1] for row in rows]),
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )

        results = json.loads(run.stdout)

        if not isinstance(results, list) or len(results) != 1:
            raise RecoveryWorkerError(
                "Invalid recovery worker response"
            )

        if results[0] == {}:
            return None

        if not isinstance(results[0], dict):
            raise RecoveryWorkerError(
                "Invalid recovery result"
            )

        result = results[0]

        if result.get("sequence_candidate") != sequence:
            return None

        result["source_message_ids"] = [
            row[0] for row in rows
        ]

        result["first_reception_at"] = rows[0][2]
        result["last_reception_at"] = rows[-1][2]
        result["assembly_scope"] = "capture_session"

        return result

    except (
        ValueError,
        TypeError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        raise RecoveryWorkerError(
            "FUNcube recovery worker failed"
        ) from exc


def persist_recovery(connection, session_key, sequence):
    """Persist one canonical assembly without creating receptions."""

    rows = source_rows(connection, session_key, sequence)
    result = recover_rows(rows, sequence)

    # Acquire the write lock only after worker completion.
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")

    current_rows = source_rows(
        connection, session_key, sequence
    )

    if current_rows != rows:
        raise RecoveryWorkerError(
            "FUNcube source frames changed during recovery"
        )

    if result is None:
        invalidate_recovery(connection, session_key, sequence)
        return None

    source_ids = result["source_message_ids"]

    if not source_ids:
        return None

    # Stable canonical owner for repeated recovery.
    owner_id = min(source_ids)

    row = connection.execute("""
        SELECT metadata
        FROM messages
        WHERE id = ?
          AND norad_id = ?
    """, (owner_id, NORAD_ID)).fetchone()

    if row is None:
        return None

    metadata = json.loads(row[0] or "{}")

    if metadata.get("funcube_whole_orbit") != result:
        metadata["funcube_whole_orbit"] = result

        connection.execute("""
            UPDATE messages
            SET metadata = ?
            WHERE id = ?
              AND norad_id = ?
        """, (
            json.dumps(metadata, allow_nan=False),
            owner_id,
            NORAD_ID,
        ))

    return owner_id



def invalidate_recovery(connection, session_key, sequence):
    """Remove stale assemblies when their source set is no longer valid."""

    connection.execute("""
        UPDATE messages
        SET metadata = json_remove(
            metadata, '$.funcube_whole_orbit'
        )
        WHERE norad_id = ?
          AND capture_session_key = ?
          AND json_valid(metadata)
          AND json_extract(
              metadata,
              '$.funcube_whole_orbit.sequence_candidate'
          ) = ?
    """, (NORAD_ID, session_key, sequence))


def recover_saved_message(connection, normalized):
    """Trigger recovery only for eligible FUNcube Whole Orbit frames."""

    if normalized.get("norad_id") != NORAD_ID:
        return None

    if normalized.get("decode_status") != "decoded":
        return None

    metadata = normalized.get("metadata") or {}

    if metadata.get("verified") is False:
        return None

    if (
        metadata.get("crc_ok") == False
        or metadata.get("crc_valid") == False
    ):
        return None

    telemetry = metadata.get("application_telemetry") or {}

    if telemetry.get("decoder") != "funcube_1":
        return None

    if telemetry.get("packet_type") not in {
        f"WO{i}" for i in range(1, 13)
    }:
        return None

    session = normalized.get("capture_session_key")
    sequence = telemetry.get("sequence_candidate")

    if not session or type(sequence) is not int:
        return None

    if not 0 <= sequence < 2**24:
        return None

    return persist_recovery(connection, session, sequence)
