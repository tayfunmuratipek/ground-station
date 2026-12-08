import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import database
from app.public_export import export_public_snapshot
from app.validate_public_archive import verify_public_archive


class TestPublicExport(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root / "station.db"
        self.enterContext(patch.object(database, "DATABASE_PATH", self.db))
        database.initialize_database()
        self.output = self.root / "stage"
        self.manifest = self.root / "media.json"

    def message(self, captured_at, status="decoded"):
        return database.save_message({
            "norad_id": 41557, "satellite_name": "NuSat 1",
            "captured_at": captured_at, "frequency_hz": 436_445_000,
            "decoder": "gr-satellites", "message_content": "Review before publishing",
            "payload_hex": "0102", "decode_status": status,
            "raw_file_path": "/private/coordinate-cache/recording.iq",
            "metadata": {"location": [28.1, -15.4], "capture_key": "private-key"},
        })

    def test_builds_public_daily_archive_without_private_columns(self):
        older = self.message("2026-12-05T12:00:00Z")
        latest = self.message("2026-12-07T01:00:00+02:00")
        self.message("2026-12-07T12:00:00Z")
        self.assertEqual(export_public_snapshot(
            self.db, self.output, [older, latest], latest_limit=1,
        ), 2)

        feed = json.loads((self.output / "latest.json").read_text())
        self.assertEqual(feed["total_messages"], 2)
        self.assertEqual([row["id"] for row in feed["messages"]], [f"msg-{latest}"])
        self.assertEqual(feed["messages"][0]["received_at"], "2026-12-06T23:00:00.000000+00:00")
        index = json.loads((self.output / "messages/index.json").read_text())
        self.assertEqual([page["path"].split("/")[0] for page in index["pages"]],
                         ["2026-12-06", "2026-12-05"])
        self.assertEqual(feed["messages"][0]["archive_page"], index["pages"][0]["path"])
        published = "".join(path.read_text() for path in self.output.rglob("*.json"))
        for private_value in (
            "coordinate-cache", "private-key", "Review before publishing", '"payload_hex"',
        ):
            self.assertNotIn(private_value, published)

    def test_stages_selected_image_audio_video_and_telemetry_file(self):
        message_id = self.message("2026-12-07T12:00:00Z")
        entries = [
            ("private-photo.png", b"image bytes", "image"),
            ("private-audio.wav", b"audio bytes", "audio"),
            ("private-video.mp4", b"video bytes", "video"),
            ("private-telemetry.csv", b"time,voltage\n0,3.8\n", "file"),
        ]
        for filename, body, _ in entries:
            (self.root / filename).write_bytes(body)
        self.manifest.write_text(json.dumps({
            str(message_id): [{"path": filename} for filename, _, _ in entries],
        }))
        export_public_snapshot(
            self.db, self.output, [message_id], media_manifest=self.manifest,
            include_payload=True,
        )
        message = json.loads((self.output / "latest.json").read_text())["messages"][0]
        self.assertEqual(message["payload_hex"], "0102")
        self.assertEqual(message["decoded_message"], "Review before publishing")
        self.assertEqual(len(message["media"]), 4)
        for attachment, (filename, body, kind) in zip(message["media"], entries):
            self.assertEqual(attachment["kind"], kind)
            self.assertNotIn(filename, attachment["path"])
            self.assertEqual((self.output / attachment["path"]).read_bytes(), body)

    def test_rejects_unapproved_or_undecoded_messages(self):
        approved = self.message("2026-12-07T12:00:00Z")
        failed = self.message("2026-12-07T12:01:00Z", status="failed")
        with self.assertRaisesRegex(ValueError, "undecoded"):
            export_public_snapshot(self.db, self.output, [approved, failed])
        self.assertFalse(self.output.exists())

        self.manifest.write_text(json.dumps({str(failed): []}))
        with self.assertRaisesRegex(ValueError, "selected message IDs"):
            export_public_snapshot(self.db, self.output, [approved], media_manifest=self.manifest)
        self.assertFalse(self.output.exists())

    def test_archive_pages_hold_fifty_and_a_sealed_page_keeps_its_url(self):
        message_ids = [self.message("2026-12-07T12:00:00Z") for _ in range(51)]
        export_public_snapshot(self.db, self.output, message_ids)
        index = json.loads((self.output / "messages/index.json").read_text())
        self.assertEqual([page["count"] for page in index["pages"]], [1, 50])
        self.assertEqual(sum(
            len(json.loads((self.output / "messages" / page["path"]).read_text())["messages"])
            for page in index["pages"]
        ), 51)

        message_ids.append(self.message("2026-12-07T10:00:00Z"))
        later_output = self.root / "next-stage"
        export_public_snapshot(self.db, later_output, message_ids)
        new_index = json.loads((later_output / "messages/index.json").read_text())
        self.assertEqual([page["count"] for page in new_index["pages"]], [2, 50])
        self.assertEqual(new_index["pages"][1]["path"], index["pages"][1]["path"])

    def test_validation_rejects_missing_or_corrupted_published_media(self):
        message_id = self.message("2026-12-07T12:00:00Z")
        source = self.root / "beacon.wav"
        source.write_bytes(b"fixture bytes")
        self.manifest.write_text(json.dumps({str(message_id): [{"path": source.name}]}))
        export_public_snapshot(self.db, self.output, [message_id], media_manifest=self.manifest)

        self.assertEqual(verify_public_archive(self.output), (1, 1, 1))
        attachment, = (self.output / "media").iterdir()
        attachment.write_bytes(b"changed bytes")
        with self.assertRaisesRegex(ValueError, "media hash mismatch"):
            verify_public_archive(self.output)
        attachment.unlink()
        with self.assertRaisesRegex(ValueError, "missing or unsafe media file"):
            verify_public_archive(self.output)

    def test_tiff_preview_is_published_and_checked_with_original(self):
        message_id = self.message("2026-12-07T12:00:00Z")
        (self.root / "source.tiff").write_bytes(b"TIFF fixture")
        (self.root / "small.png").write_bytes(bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
            "0000000a49444154789c636000000002000148afa4710000000049454e44ae426082"
        ))
        self.manifest.write_text(json.dumps({str(message_id): [{"path": "source.tiff"}]}))
        with self.assertRaisesRegex(ValueError, "TIFF attachment requires a preview_png"):
            export_public_snapshot(self.db, self.output, [message_id], media_manifest=self.manifest)

        self.manifest.write_text(json.dumps({
            str(message_id): [{"path": "source.tiff", "preview_png": "small.png"}],
        }))
        export_public_snapshot(self.db, self.output, [message_id], media_manifest=self.manifest)

        self.assertEqual(verify_public_archive(self.output), (1, 1, 2))
        attachment = json.loads((self.output / "latest.json").read_text())["messages"][0]["media"][0]
        self.assertTrue(attachment["path"].endswith(".tiff"))
        preview = self.output / attachment["preview"]["path"]
        self.assertEqual(preview.read_bytes(), (self.root / "small.png").read_bytes())
        preview.unlink()
        with self.assertRaisesRegex(ValueError, "missing or unsafe media file"):
            verify_public_archive(self.output)

    def test_attachment_path_cannot_escape_manifest_directory(self):
        message_id = self.message("2026-12-07T12:00:00Z")
        media = self.root / "media"
        media.mkdir()
        (self.root / "private.txt").write_text("private")
        manifest = media / "manifest.json"
        manifest.write_text(json.dumps({str(message_id): [{"path": "../private.txt"}]}))
        with self.assertRaisesRegex(ValueError, "inside the media manifest"):
            export_public_snapshot(self.db, self.output, [message_id], media_manifest=manifest)
        self.assertFalse(self.output.exists())
