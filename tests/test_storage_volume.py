from contextlib import closing
from pathlib import Path
import hashlib
import sqlite3
import tempfile
import unittest

from app.database_backup import backup_database
from app.iq_storage import IQStorage
from app.storage_volume import StorageVolume, StorageVolumeError


class TestStorageVolume(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_missing_mount_does_not_create_fallback_directory(self):
        raw = self.root / "disk" / "raw"
        with self.assertRaises(StorageVolumeError):
            IQStorage(base_dir=raw, volume=StorageVolume(self.root / "disk"))
        self.assertFalse(raw.parent.exists())

    def test_backup_copies_committed_wal_data_and_keeps_source(self):
        source = self.root / "station.db"
        destination = self.root / "backup" / "station.db"
        with closing(sqlite3.connect(source)) as live:
            live.execute("PRAGMA journal_mode=WAL")
            live.execute("CREATE TABLE sample (value TEXT)")
            live.execute("INSERT INTO sample VALUES ('committed')")
            live.commit()
            digest = backup_database(source, destination)
            with closing(sqlite3.connect(destination)) as restored:
                self.assertEqual(restored.execute("SELECT value FROM sample").fetchall(), [("committed",)])
            self.assertEqual(digest, hashlib.sha256(destination.read_bytes()).hexdigest())
            with self.assertRaises(FileExistsError):
                backup_database(source, destination)
            self.assertEqual(live.execute("SELECT COUNT(*) FROM sample").fetchone()[0], 1)
