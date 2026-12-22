"""Regression for metadata publication after media recovery."""

import hashlib
import json
import sqlite3
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from app.public_metadata import publish_metadata


class MixedMediaRecoveryTests(unittest.TestCase):

    def test_metadata_after_media_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            checkout = root / "tree"
            public = checkout / "web/data/public"
            metadata = public / "metadata"
            archive = public / "messages"
            assets = checkout / "web/assets"

            metadata.mkdir(parents=True)
            archive.mkdir(parents=True)
            assets.mkdir(parents=True)

            (archive / "index.json").write_text("{}")
            (archive / "page.json").write_text("{}")
            (assets / "dark-lrpt.json").write_text("[]")

            db = root / "fixture.sqlite"

            with sqlite3.connect(db) as conn:
                conn.executescript("""
                    CREATE TABLE messages (
                        id INTEGER PRIMARY KEY,
                        decode_status TEXT,
                        metadata TEXT
                    );

                    CREATE TABLE public_publish_queue (
                        message_id INTEGER,
                        batch_id TEXT
                    );

                    CREATE TABLE public_publish_batches (
                        id TEXT,
                        confirmed_at TEXT
                    );

                    INSERT INTO messages VALUES
                        (8842, 'decoded', '{}'),
                        (8841, 'decoded', '{}');

                    INSERT INTO public_publish_queue VALUES
                        (8842, 'batch'),
                        (8841, 'batch');

                    INSERT INTO public_publish_batches VALUES
                        ('batch', 'confirmed');
                """)

            received = "2026-12-21T04:15:03Z"

            original = {
                "id": "msg-8842",
                "received_at": received,
                "protocol": "LRPT",
            }

            ordinary = {
                "id": "msg-8841",
                "received_at": received,
                "telemetry": {"type": "test"},
            }

            blob = b"synthetic-media-fixture"
            sha = hashlib.sha256(blob).hexdigest()

            item = {
                "path": f"media/{sha}.png",
                "size_bytes": len(blob),
                "label": "Image",
            }

            fields = {
                "media": [item],
                "telemetry": {"type": "satellite_media"},
            }

            def enrich(row, segment, jobs):
                if row["id"] == 8842:
                    return dict(original)
                return dict(ordinary)

            def recover(row, published):
                if row["id"] == 8842:
                    return fields, blob
                return None

            def prepare(public_dir, products):
                target = public_dir / item["path"]
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(blob)

            def fake_git(*args):
                return "test-revision"

            with (
                patch(
                    "tempfile.TemporaryDirectory"
                ) as temporary,
                patch(
                    "app.public_publish.git",
                    side_effect=fake_git,
                ),
                patch(
                    "app.public_publish.load_index",
                    return_value={"page.json": {}},
                ),
                patch(
                    "app.public_publish.page_messages",
                    return_value=[original, ordinary],
                ),
                patch(
                    "app.public_publish.prepare_products",
                    side_effect=prepare,
                ),
                patch(
                    "app.public_media_recovery.recover_media",
                    side_effect=recover,
                ),
                patch(
                    "app.public_metadata.reception_segment",
                    return_value=None,
                ),
                patch(
                    "app.public_metadata.PublicMetadata"
                ) as enricher,
            ):
                temporary.return_value.__enter__.return_value = str(root)
                enricher.return_value.enrich.side_effect = enrich

                count = publish_metadata(
                    db,
                    root / "station.json",
                    root / "cache.git",
                )

            self.assertEqual(count, 2)

            self.assertEqual(
                json.loads(
                    (metadata / "msg-8842.json").read_text()
                )["media"],
                [item],
            )

            self.assertEqual(
                json.loads(
                    (metadata / "msg-8841.json").read_text()
                ),
                ordinary,
            )

            self.assertEqual(
                (public / item["path"]).read_bytes(),
                blob,
            )


if __name__ == "__main__":
    unittest.main()
