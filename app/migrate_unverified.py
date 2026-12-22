"""Reevaluate previously quarantined, unpublished packet candidates."""

import argparse
import json
import re
import sqlite3

from collections import Counter
from pathlib import Path

from app.message_verification import classify


ELIGIBLE = {
    "unverified_eligible",
    "raw_transport_eligible",
}


def migrate(connection, withdrawn, apply=False):
    connection.row_factory = sqlite3.Row
    counts = Counter()

    if apply:
        connection.execute("BEGIN IMMEDIATE")

    try:
        rows = connection.execute("""
            SELECT m.*,
                   q.message_id AS queued_id
            FROM messages m
            LEFT JOIN public_publish_queue q
                ON q.message_id = m.id
            WHERE m.decode_status = 'decoded'
              AND json_extract(
                  m.metadata,
                  '$.verification.publication_status'
              ) = 'technical_only'
            ORDER BY m.id
        """).fetchall()

        for original in rows:
            row = dict(original)
            mid = row["id"]

            if f"msg-{mid}" in withdrawn:
                counts["withdrawn_preserved"] += 1
                continue

            if row["queued_id"] is not None:
                counts["queued_preserved"] += 1
                continue

            meta = json.loads(row["metadata"] or "{}")
            row["metadata"] = meta

            result = classify(row)
            status = result["publication_status"]

            if status not in ELIGIBLE:
                counts["quarantine_preserved"] += 1
                continue

            payload = row.get("payload_hex")

            if not isinstance(payload, str) or not re.fullmatch(
                r"(?:[0-9a-fA-F]{2})+", payload
            ):
                counts["invalid_payload_preserved"] += 1
                continue

            if meta.get("verified") is False:
                counts["verification_failure_preserved"] += 1
                continue

            if (meta.get("content_text") or {}).get("kind") in (
                "aprs_direct", "store_forward"
            ):
                counts["private_content_preserved"] += 1
                continue

            counts[status] += 1

            if apply:
                meta["verification"] = result

                connection.execute("""
                    UPDATE messages
                    SET metadata = ?
                    WHERE id = ?
                """, (
                    json.dumps(meta, ensure_ascii=False),
                    mid,
                ))

        if apply:
            connection.commit()

        return counts

    except Exception:
        if apply:
            connection.rollback()
        raise


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--db", required=True)
    parser.add_argument("--registry", required=True)
    parser.add_argument("--apply", action="store_true")

    args = parser.parse_args()

    registry = json.loads(
        Path(args.registry).read_text()
    )

    withdrawn = registry["messages"]

    if not isinstance(withdrawn, dict):
        raise ValueError("Invalid retraction registry")

    path = Path(args.db).resolve()

    if not path.is_file():
        raise FileNotFoundError(path)

    mode = "rw" if args.apply else "ro"

    connection = sqlite3.connect(
        f"{path.as_uri()}?mode={mode}",
        uri=True,
        timeout=30,
    )

    try:
        counts = migrate(
            connection,
            withdrawn,
            apply=args.apply,
        )

        print("MODE:", "APPLY" if args.apply else "DRY RUN")

        for key, count in sorted(counts.items()):
            print(key, count)

        print("TOTAL:", sum(counts.values()))

    finally:
        connection.close()


if __name__ == "__main__":
    main()
