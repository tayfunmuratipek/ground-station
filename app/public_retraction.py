"""Withdraw invalid receptions without deleting original database records."""

import argparse
import fcntl
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.public_publish import (
    digest,
    load_index,
    page_messages,
    read_json,
)
from app.public_export import write_json, ARCHIVE_PAGE_SIZE


def retract(public, message_ids, reason):
    public = Path(public)
    archive = public / "messages"
    index_path = archive / "index.json"
    index = load_index(index_path.read_bytes())

    targets = set(message_ids)
    found = set()
    pages = []
    remaining = []
    obsolete = []
    locations = {}

    for path, entry in index.items():
        messages = page_messages(
            path, (archive / path).read_bytes()
        )

        removed = [
            m for m in messages if m["id"] in targets
        ]

        kept = [
            m for m in messages if m["id"] not in targets
        ]

        found.update(m["id"] for m in removed)

        if removed:
            obsolete.append(archive / path)

            if not kept:
                continue

            data = (
                json.dumps(
                    {
                        "schema_version": 1,
                        "date": path[:10],
                        "messages": kept,
                    },
                    ensure_ascii=False,
                    allow_nan=False,
                    indent=2,
                ) + "\n"
            ).encode()

            label = path.rsplit("-", 1)[0]
            path = f"{label}-{digest(data)}.json"

            (archive / path).write_bytes(data)

        pages.append({
            **entry,
            "path": path,
            "count": len(kept),
        })

        for message in kept:
            mid = message["id"]

            if mid in locations:
                raise ValueError(f"Duplicate archive ID: {mid}")

            locations[mid] = path

            remaining.append({
                **message,
                "archive_page": path,
            })

    if found != targets:
        raise ValueError(
            f"Missing archive messages: {targets - found}"
        )

    remaining.sort(
        key=lambda m: (
            datetime.fromisoformat(m["received_at"]),
            m["id"],
        ),
        reverse=True,
    )

    previous = read_json(public / "passes.json")["passes"]
    passes = []

    for group in previous:
        items = []

        for item in group["items"]:
            mid = item["id"]

            if mid in targets:
                continue

            if mid not in locations:
                raise ValueError(
                    f"Missing archive reference: {mid}"
                )

            items.append({
                **item,
                "archive_page": locations[mid],
            })

        if items:
            passes.append({
                **group,
                "items": items,
            })

    passes.sort(
        key=lambda group: (
            datetime.fromisoformat(
                group["items"][0]["received_at"]
            ),
            group["items"][0]["id"],
        ),
        reverse=True,
    )

    feed = read_json(public / "latest.json")

    feed["messages"] = remaining[:ARCHIVE_PAGE_SIZE]

    feed["receptions"] = [
        item for item in feed.get("receptions", [])
        if item["id"] not in targets
    ]

    feed["total_messages"] = len(remaining)
    feed["total_passes"] = len(passes)
    feed["total_satellites"] = len({
        group["identity"] for group in passes
    })
    feed["latest_passes"] = passes[:10]
    feed["updated_at"] = datetime.now(
        timezone.utc
    ).isoformat(timespec="seconds")

    write_json(index_path, {
        "schema_version": 2,
        "pages": pages,
    })

    write_json(public / "latest.json", feed)

    write_json(public / "passes.json", {
        "schema_version": 1,
        "passes": passes,
    })

    registry_path = public / "retractions.json"

    registry = (
        read_json(registry_path)
        if registry_path.exists()
        else {"schema_version": 1, "messages": {}}
    )

    for mid in sorted(found):
        registry["messages"][mid] = {
            "reason": reason,
            "withdrawn_at": feed["updated_at"],
        }

        (public / "metadata" / f"{mid}.json").unlink(
            missing_ok=True
        )

    write_json(registry_path, registry)

    for path in obsolete:
        path.unlink()

    return {
        "withdrawn": sorted(found),
        "total_messages": len(remaining),
        "total_passes": len(passes),
        "total_satellites": feed["total_satellites"],
    }


def verified_duplicate_reception(db, message_id):
    """Validate an explicitly marked duplicate against its original."""
    row = db.execute("""
        SELECT original.id
        FROM messages duplicate
        JOIN messages original
          ON original.id = json_extract(
              duplicate.metadata,
              '$.duplicate_reception.original_message_id'
          )
        JOIN public_publish_queue q
          ON q.message_id = original.id
        JOIN public_publish_batches b
          ON b.id = q.batch_id
        WHERE duplicate.id = ?
          AND original.id < duplicate.id
          AND duplicate.capture_segment_id IS NOT NULL
          AND original.capture_segment_id = duplicate.capture_segment_id
          AND original.capture_session_key IS duplicate.capture_session_key
          AND original.norad_id = duplicate.norad_id
          AND original.decoder = 'gr-satellites'
          AND duplicate.decoder = original.decoder
          AND original.decoder_version IS duplicate.decoder_version
          AND original.message_type = 'kiss_frame'
          AND duplicate.message_type = original.message_type
          AND original.decode_status = 'decoded'
          AND duplicate.decode_status = original.decode_status
          AND original.payload_hex IS NOT NULL
          AND length(original.payload_hex) > 0
          AND original.payload_hex = duplicate.payload_hex
          AND json_extract(
              original.metadata, '$.decoder_output_format'
          ) = 'kiss'
          AND json_extract(
              duplicate.metadata, '$.decoder_output_format'
          ) = 'kiss'
          AND json_extract(
              original.metadata,
              '$.duplicate_reception.original_message_id'
          ) IS NULL
          AND json_extract(
              duplicate.metadata,
              '$.duplicate_reception.reason'
          ) = 'kiss_reprocessing_timestamp_drift'
          AND b.confirmed_at IS NOT NULL
    """, (message_id,)).fetchone()

    return row[0] if row is not None else None


def duplicate_original_is_public(public, original_id, targets):
    """Ensure the canonical reception remains in the public archive."""
    public = Path(public)
    original = f"msg-{original_id}"

    if original_id in targets:
        return False

    registry_path = public / "retractions.json"

    if registry_path.exists():
        registry = read_json(registry_path)

        if registry.get("schema_version") != 1:
            raise ValueError("Invalid retraction registry version")

        withdrawn = registry.get("messages")

        if not isinstance(withdrawn, dict):
            raise ValueError("Invalid retraction registry")

        if original in withdrawn:
            return False

    archive = public / "messages"
    index = load_index((archive / "index.json").read_bytes())

    matches = 0

    for path in index:
        messages = page_messages(
            path, (archive / path).read_bytes()
        )
        matches += sum(
            message["id"] == original
            for message in messages
        )

    return matches == 1


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--public", required=True, type=Path)
    parser.add_argument(
        "--message-id",
        required=True,
        type=int,
        action="append",
    )
    parser.add_argument("--reason", required=True)
    parser.add_argument("--apply", action="store_true")

    args = parser.parse_args()

    lock_path = args.db.with_suffix(
        args.db.suffix + ".public-publish.lock"
    )

    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)

        with sqlite3.connect(
            args.db.resolve().as_uri() + "?mode=ro",
            uri=True,
        ) as db:

            for mid in args.message_id:
                row = db.execute("""
                    SELECT
                        json_extract(m.metadata, '$.verified'),
                        b.confirmed_at,
                        json_extract(
                            m.metadata,
                            '$.verification.publication_status'
                        )
                    FROM messages m
                    JOIN public_publish_queue q
                        ON q.message_id = m.id
                    JOIN public_publish_batches b
                        ON b.id = q.batch_id
                    WHERE m.id = ?
                """, (mid,)).fetchone()

                duplicate_eligible = False

                if (
                    row
                    and row[1]
                    and args.reason == "kiss_reprocessing_timestamp_drift"
                ):
                    original_id = verified_duplicate_reception(db, mid)

                    if original_id is not None:
                        duplicate_eligible = duplicate_original_is_public(
                            args.public,
                            original_id,
                            set(args.message_id),
                        )

                if (
                    not row
                    or not row[1]
                    or (
                        args.reason == "kiss_reprocessing_timestamp_drift"
                        and not duplicate_eligible
                    )
                    or (
                        args.reason != "kiss_reprocessing_timestamp_drift"
                        and row[0] != 0
                        and row[2] != "technical_only"
                    )
                ):
                    raise ValueError(
                        f"Message {mid} is not eligible"
                    )

                print(f"ELIGIBLE: msg-{mid}")

            pending = db.execute("""
                SELECT COUNT(*)
                FROM public_publish_batches
                WHERE confirmed_at IS NULL
            """).fetchone()[0]

            if pending:
                raise ValueError(
                    "Unconfirmed publication batch exists"
                )

        if not args.apply:
            print("DRY RUN: No files modified")
            return

        result = retract(
            args.public,
            [f"msg-{mid}" for mid in args.message_id],
            args.reason,
        )

        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
