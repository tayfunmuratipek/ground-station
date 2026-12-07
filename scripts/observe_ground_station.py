"""Sample a running Ground Station service without changing its configuration or database."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time


TIMING = re.compile(
    r"Capture timing checks=(\d+) failures=(\d+) max_delay_ms=([\d.]+) max_runtime_ms=([\d.]+)"
)


def command(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=30).stdout


def file_size(path):
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def directory_bytes(path):
    if not path.is_dir():
        return None
    return sum(file_size(Path(root) / name) for root, _, files in os.walk(path) for name in files)


def sample(storage, unit):
    db = Path(storage["database_dir"]) / "groundstation.db"
    raw = Path(storage["raw_dir"])
    scratch = Path(storage.get("decoder_scratch_dir", raw.parent / "decoder-work"))
    properties = command(
        "systemctl", "show", unit, "--property=ActiveState,SubState,NRestarts,InvocationID",
    )
    status = dict(line.split("=", 1) for line in properties.splitlines() if "=" in line)
    counts = {}
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
        connection.execute("BEGIN")
        for table in ("capture_sessions", "capture_segments", "decode_jobs"):
            counts[table] = dict(connection.execute(f"SELECT status, COUNT(*) FROM {table} GROUP BY status"))
        counts["messages"] = connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0]

    return {
        "at": datetime.now(timezone.utc).isoformat(),
        "service": status,
        "db_bytes": {suffix or "main": file_size(Path(str(db) + suffix))
                     for suffix in ("", "-wal", "-shm", "-journal")},
        "database_free_bytes": shutil.disk_usage(db.parent).free,
        "raw_bytes": directory_bytes(raw),
        "raw_free_bytes": shutil.disk_usage(raw).free if raw.is_dir() else None,
        "scratch_bytes": directory_bytes(scratch),
        "counts": counts,
    }


def timing_summary(unit, since):
    try:
        journal = command("journalctl", "--no-pager", "-q", "-u", unit,
                          "--since", f"@{int(since)}", "-o", "cat")
    except (OSError, subprocess.SubprocessError) as error:
        return {"error": str(error)}
    reports = TIMING.findall(journal)
    if not reports:
        return {"windows": 0, "detail": "No timing records visible in the service journal"}
    return {
        "windows": len(reports),
        "checks": sum(int(report[0]) for report in reports),
        "failures": sum(int(report[1]) for report in reports),
        "max_delay_ms": max(float(report[2]) for report in reports),
        "max_runtime_ms": max(float(report[3]) for report in reports),
    }


def print_event(**event):
    print(json.dumps(event, sort_keys=True), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/opt/ground-station/config/station.json"))
    parser.add_argument("--unit", default="ground-station.service")
    parser.add_argument("--duration", type=int, default=3600, help="Observation time in seconds")
    parser.add_argument("--interval", type=int, default=300, help="Sample interval in seconds")
    args = parser.parse_args()
    if args.duration <= 0 or args.interval <= 0:
        parser.error("duration and interval must be positive")

    storage = json.loads(args.config.read_text())["storage"]
    since = time.time()
    deadline = time.monotonic() + args.duration
    first = last = None
    errors = 0
    invocation_ids = set()
    inactive = 0
    samples = 0
    while True:
        try:
            observation = sample(storage, args.unit)
        except (OSError, sqlite3.Error, subprocess.SubprocessError) as error:
            print_event(event="sample_error", error=str(error))
            errors += 1
        else:
            print_event(event="sample", **observation)
            samples += 1
            if first is None:
                first = observation
            last = observation
            invocation = observation["service"].get("InvocationID")
            if invocation:
                invocation_ids.add(invocation)
            inactive += observation["service"].get("ActiveState") != "active"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(args.interval, remaining))

    growth = {}
    if first is not None and last is not first:
        growth["sqlite_bytes"] = sum(last["db_bytes"].values()) - sum(first["db_bytes"].values())
        for name in ("raw_bytes", "scratch_bytes"):
            if first[name] is not None and last[name] is not None:
                growth[name] = last[name] - first[name]

    print_event(event="summary", samples=samples, sample_errors=errors,
                inactive_samples=inactive, service_invocations=len(invocation_ids),
                growth=growth, timing=timing_summary(args.unit, since))
    if first is None:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
