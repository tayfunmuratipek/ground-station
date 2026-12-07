"""Create and verify a SQLite snapshot on a selected storage volume."""

import argparse
from contextlib import closing
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile

from app.storage_volume import StorageVolume


def backup_database(source, destination, *, volume=None, min_free_bytes=0):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).absolute()
    volume = volume or StorageVolume()
    directory = volume.prepare(destination.parent)

    with volume.lock(directory) as device:
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live:
            pages = live.execute("PRAGMA page_count").fetchone()[0]
            page_size = live.execute("PRAGMA page_size").fetchone()[0]
            if shutil.disk_usage(directory).free - pages * page_size < min_free_bytes:
                raise OSError("Insufficient free space for database backup")

            with tempfile.NamedTemporaryFile(dir=directory, suffix=".sqlite", delete=False) as file:
                temporary = Path(file.name)
            try:
                volume.check(temporary)
                if device is not None and temporary.stat().st_dev != device:
                    raise OSError("Database backup volume changed")

                with closing(sqlite3.connect(temporary)) as snapshot:
                    live.backup(snapshot, pages=128)
                    snapshot.execute("PRAGMA journal_mode=DELETE").fetchone()
                with closing(sqlite3.connect(temporary.as_uri() + "?mode=ro", uri=True)) as snapshot:
                    if snapshot.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                        raise OSError("SQLite backup did not pass quick_check")
                if shutil.disk_usage(directory).free < min_free_bytes:
                    raise OSError("Database backup would leave insufficient free space")

                with temporary.open("rb") as file:
                    os.fsync(file.fileno())
                volume.check(directory)
                temporary.rename(destination)
                directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
                with destination.open("rb") as file:
                    return hashlib.file_digest(file, "sha256").hexdigest()
            finally:
                temporary.unlink(missing_ok=True)
                for suffix in ("-journal", "-wal", "-shm"):
                    Path(str(temporary) + suffix).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mount", type=Path)
    parser.add_argument("--uuid")
    parser.add_argument("--min-free-bytes", type=int, default=512 * 1024**2)
    args = parser.parse_args()
    if args.min_free_bytes < 0:
        parser.error("--min-free-bytes cannot be negative")
    sha256 = backup_database(
        args.db, args.output, volume=StorageVolume(args.mount, args.uuid),
        min_free_bytes=args.min_free_bytes,
    )
    print(f"{sha256}  {args.output}")


if __name__ == "__main__":
    main()
