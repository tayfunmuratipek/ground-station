"""Inspect a live or restored Ground Station SQLite database without writing to it."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3


STATUS_TABLES = ("listening_tasks", "capture_sessions", "capture_segments", "decode_jobs")


def check_database(path):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.execute("BEGIN")
        integrity = [row[0] for row in db.execute("PRAGMA quick_check")]
        foreign_keys = db.execute("PRAGMA foreign_key_check").fetchall()
        counts = {
            table: dict(db.execute(f"SELECT status, COUNT(*) FROM {table} GROUP BY status"))
            for table in STATUS_TABLES
        }
        pending_dispatch = db.execute("""
            SELECT COUNT(*), MIN(ended_at)
            FROM capture_segments
            WHERE status = 'completed' AND json_extract(metadata, '$.decode_dispatch_pending') = 1
        """).fetchone()
        pending_decode = db.execute("""
            SELECT COUNT(*), MIN(created_at) FROM decode_jobs
            WHERE status = 'pending'
        """).fetchone()
        journal_mode = db.execute("PRAGMA journal_mode").fetchone()[0]

    return {
        "quick_check": integrity,
        "foreign_key_violations": len(foreign_keys),
        "status_counts": counts,
        "dispatch_pending": {"count": pending_dispatch[0], "oldest_ended_at": pending_dispatch[1]},
        "decode_pending": {"count": pending_decode[0], "oldest_created_at": pending_decode[1]},
        "journal_mode": journal_mode,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    report = check_database(args.db)
    print(json.dumps(report, indent=2, sort_keys=True))
    if report["quick_check"] != ["ok"] or report["foreign_key_violations"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
