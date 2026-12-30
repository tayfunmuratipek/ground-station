from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.public_export import write_json, write_message_archive
from app.public_publish import PublicationQueue, git, publish_once, read_json
from app import database


class TestPublicPublish(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "station.db"
        db_path = patch.object(database, "DATABASE_PATH", self.db)
        db_path.start()
        self.addCleanup(db_path.stop)
        database.initialize_database()
        self.queue = PublicationQueue(self.db)

    def save_message(self, timestamp, status="decoded"):
        return database.save_message({
            "norad_id": 41557, "satellite_name": "NuSat 1",
            "captured_at": timestamp, "message_content": "private text",
            "payload_hex": "ABCD", "raw_file_path": "/private/recording.iq",
            "decode_status": status,
        })

    def test_auto_enrollment_starts_at_current_id_and_skips_failed_messages(self):
        old = self.save_message("2026-12-07T10:00:00Z")
        self.queue.enroll_new()
        live = {
            "start_at": "2026-12-07T10:00:00Z", "end_at": "2026-12-07T10:05:00Z",
            "center_frequency_hz": 137800000, "low_hz": 137780000,
            "high_hz": 137820000, "bandwidth_hz": 40000, "capture_mode": "live",
        }
        database.create_capture_session(live, "live-session")
        database.create_capture_session({**live, "capture_mode": "dry_run"}, "test-session")
        observation = {
            "norad_id": 41189, "satellite_name": "ORBCOMM FM116",
            "captured_at": "2026-12-07T10:01:00Z", "frequency_hz": 137800000,
            "decoder": "orbcomm", "protocol": "ORBCOMM", "decode_status": "decoded",
            "capture_session_key": "live-session", "payload_hex": "ABCD",
            "message_content": "private text", "raw_file_path": "/private/recording.iq",
            "metadata": {"orbcomm_ephemeris": {
                "satellite_id": "0x2E", "latitude_deg": 20.43, "longitude_deg": .90,
                "altitude_km": 694.74, "speed_km_s": 7.1688,
            }},
        }
        new = database.save_message(observation)
        database.save_message({**observation, "capture_session_key": "test-session",
                               "captured_at": "2026-12-07T10:01:01Z"})
        database.save_message({**observation, "decode_status": "failed",
                               "captured_at": "2026-12-07T10:01:02Z"})
        self.save_message("2026-12-07T10:02:00Z")
        restarted = PublicationQueue(self.db)
        restarted.enroll_new()
        restarted.enroll_new()
        batch = restarted.next_batch(10)
        messages = restarted.messages(batch["id"])
        self.assertEqual([message["id"] for message in messages], [f"msg-{new}"])
        self.assertEqual(messages[0]["telemetry"]["altitude_km"], 694.74)
        self.assertIn("694.7 km", messages[0]["decoded_message"])
        self.assertEqual(messages[0]["satellite"]["norad_id"], 41189)
        self.assertEqual(messages[0]["payload_hex"], "ABCD")
        self.assertNotIn("raw_file_path", messages[0])
        self.assertNotIn("private text", str(messages[0]))
        restarted.enqueue([old])
        restarted.confirm(batch["id"])
        next_batch = restarted.next_batch(10)
        self.assertEqual(restarted.messages(next_batch["id"])[0]["id"], f"msg-{old}")

    def test_verified_public_frame_carries_forwarding_evidence(self):
        live = {
            "start_at": "2026-12-29T10:00:00Z", "end_at": "2026-12-29T10:05:00Z",
            "center_frequency_hz": 437250000, "low_hz": 437230000,
            "high_hz": 437270000, "bandwidth_hz": 40000, "capture_mode": "live",
        }
        database.create_capture_session(live, "verified-session")
        self.queue.enroll_new()
        message_id = database.save_message({
            "norad_id": 39430, "satellite_name": "GOMX-1",
            "captured_at": "2026-12-29T10:01:00Z", "frequency_hz": 437250000,
            "modulation": "FSK", "protocol": "AX25", "decoder": "gr-satellites",
            "decode_status": "decoded", "message_type": "kiss_frame",
            "capture_session_key": "verified-session", "payload_hex": "0102030405060708",
            "metadata": {"crc_valid": True, "application_telemetry": {"identity_status": "consistent"}},
        })
        self.queue.enroll_new()
        batch = self.queue.next_batch(10)
        published, = self.queue.messages(batch["id"])
        self.assertEqual(published["id"], f"msg-{message_id}")
        self.assertEqual(published["verification"], {
            "publication_status": "legacy_eligible",
            "integrity_status": "crc_verified",
            "identity_status": "consistent",
        })

    def test_auto_enrollment_keeps_reviewable_unverified_transport(self):
        live = {
            "start_at": "2026-12-28T10:00:00Z",
            "end_at": "2026-12-28T10:05:00Z",
            "center_frequency_hz": 437250000,
            "low_hz": 437230000,
            "high_hz": 437270000,
            "bandwidth_hz": 40000,
            "capture_mode": "live",
        }
        database.create_capture_session(live, "review-session")
        self.queue.enroll_new()
        ids = []
        for protocol, extra in (
            ("SATYAML.U482C", {}),
            ("SATYAML.LILACSAT-1", {
                "transport_analysis": {"status": "raw_transport_chunk"},
            }),
        ):
            ids.append(database.save_message({
                "norad_id": 39430,
                "satellite_name": "Reviewable satellite",
                "captured_at": "2026-12-28T10:01:00Z",
                "frequency_hz": 437250000,
                "modulation": "FSK",
                "protocol": protocol,
                "decoder": "gr-satellites",
                "decode_status": "decoded",
                "capture_session_key": "review-session",
                "payload_hex": "0102030405060708",
                "metadata": extra,
            }))

        self.queue.enroll_new()
        batch = self.queue.next_batch(10)
        self.assertIsNotNone(batch)
        published = self.queue.messages(batch["id"])
        self.assertEqual({m["id"] for m in published}, {f"msg-{i}" for i in ids})
        self.assertEqual(
            {m["verification"]["publication_status"] for m in published},
            {"unverified_eligible", "raw_transport_eligible"},
        )

    def test_manual_enrollment_keeps_reviewable_unverified_payload(self):
        message_id = database.save_message({
            "norad_id": 39430,
            "satellite_name": "GOMX-1",
            "captured_at": "2026-12-28T10:01:00Z",
            "frequency_hz": 437250000,
            "modulation": "FSK",
            "protocol": "SATYAML.U482C",
            "decoder": "gr-satellites",
            "decode_status": "decoded",
            "payload_hex": "0102030405060708",
            "metadata": {},
        })

        self.queue.enqueue([message_id])
        batch = self.queue.next_batch(10)
        self.assertIsNotNone(batch)
        published, = self.queue.messages(batch["id"])
        self.assertEqual(published["payload_hex"], "0102030405060708")
        self.assertEqual(
            published["verification"]["publication_status"],
            "unverified_eligible",
        )

    def test_auto_enrollment_rechecks_recoverable_old_quarantine(self):
        live = {
            "start_at": "2026-12-28T10:00:00Z",
            "end_at": "2026-12-28T10:05:00Z",
            "center_frequency_hz": 437250000,
            "low_hz": 437230000,
            "high_hz": 437270000,
            "bandwidth_hz": 40000,
            "capture_mode": "live",
        }
        database.create_capture_session(live, "old-quarantine-session")
        self.queue.enroll_new()
        message_id = database.save_message({
            "norad_id": 39430,
            "satellite_name": "GOMX-1",
            "captured_at": "2026-12-28T10:01:00Z",
            "frequency_hz": 437250000,
            "modulation": "FSK",
            "protocol": "SATYAML.U482C",
            "decoder": "gr-satellites",
            "decode_status": "decoded",
            "capture_session_key": "old-quarantine-session",
            "payload_hex": "0102030405060708",
            "metadata": {"verification": {
                "publication_status": "technical_only",
                "review_reasons": ["u482c_integrity_identity_unverified"],
                "reasons": [],
            }},
        })

        self.queue.enroll_new()
        batch = self.queue.next_batch(10)
        self.assertIsNotNone(batch)
        published, = self.queue.messages(batch["id"])
        self.assertEqual(published["id"], f"msg-{message_id}")
        self.assertEqual(
            published["verification"]["publication_status"],
            "unverified_eligible",
        )

    def test_manual_quarantine_stays_blocked_for_ordinary_packet(self):
        message_id = database.save_message({
            "norad_id": 39430,
            "satellite_name": "GOMX-1",
            "captured_at": "2026-12-28T10:01:00Z",
            "frequency_hz": 437250000,
            "modulation": "FSK",
            "protocol": "AX25",
            "decoder": "gr-satellites",
            "decode_status": "decoded",
            "payload_hex": "0102030405060708",
            "metadata": {"verification": {
                "publication_status": "technical_only",
                "review_reason": "Manual quarantine",
            }},
        })

        self.queue.enqueue([message_id])
        self.assertIsNone(self.queue.next_batch(10))

    def test_git_failure_retries_same_batch_after_backoff(self):
        message_id = self.save_message("2026-12-07T10:00:00Z")
        self.queue.enqueue([message_id])
        with patch("app.public_publish.time.time", return_value=100), patch(
            "app.public_publish.push_or_read_receipt", side_effect=OSError("Network unavailable"),
        ) as push:
            self.assertIn("Git publication deferred", publish_once(self.queue, self.root, None))
            self.assertIn("waiting for retry", publish_once(self.queue, self.root, None))
            push.assert_called_once()
        restarted = PublicationQueue(self.db)
        state = restarted.status()
        self.assertEqual(state["in_flight"], 1)
        self.assertEqual(state["confirmed"], 0)
        self.assertEqual(state["active_batch"]["attempts"], 1)
        self.assertEqual(state["active_batch"]["last_error"], "Network unavailable")
        self.assertIsNone(restarted.next_batch(159))
        self.assertEqual(restarted.next_batch(160)["id"], state["active_batch"]["id"])

    def test_local_git_retry_keeps_old_pages_and_waits_for_verified_pages(self):
        source = self.root / "source"
        source.mkdir()
        git(source, "init", "-b", "main")
        git(source, "config", "user.name", "Test")
        git(source, "config", "user.email", "test@example.invalid")
        public = source / "web/data/public"
        previous = {"id": "demo-1", "received_at": "2026-12-07T09:00:00+00:00"}
        old_page = write_message_archive(public / "messages", [previous])["demo-1"]
        write_json(public / "latest.json", {
            "schema_version": 1, "total_messages": 1, "messages": [{**previous, "archive_page": old_page}],
        })
        git(source, "add", ".")
        git(source, "commit", "-m", "Original archive")
        remote = self.root / "remote.git"
        cache = self.root / "cache.git"
        git(self.root, "clone", "--bare", str(source), str(remote))
        git(self.root, "clone", "--bare", str(remote), str(cache))
        git(cache, "config", "user.name", "Test")
        git(cache, "config", "user.email", "test@example.invalid")

        message_id = self.save_message("2026-12-07T10:00:00Z")
        self.queue.enqueue([message_id])

        def missing(_path):
            raise FileNotFoundError("Still deploying")

        with patch("app.public_publish.time.time", return_value=100):
            self.assertIn("Waiting for Pages", publish_once(self.queue, cache, missing))
            self.assertIn("waiting for retry", publish_once(self.queue, cache, missing))
        pushed = git(remote, "rev-parse", "main")
        active = self.queue.next_batch(160)
        self.assertIsNone(active["confirmed_at"])
        deployed = self.root / "deployed"
        git(self.root, "clone", str(remote), str(deployed))
        published = deployed / "web/data/public"
        old_file = f"messages/{old_page}"
        self.assertEqual((published / old_file).read_bytes(), (public / old_file).read_bytes())
        self.assertEqual(read_json(published / "latest.json")["total_messages"], 2)

        restarted = PublicationQueue(self.db)
        def tampered(path):
            data = (published / path).read_bytes()
            return data + b" " if path.startswith("messages/2026-") else data

        with patch("app.public_publish.time.time", return_value=160):
            self.assertIn("hash mismatch", publish_once(restarted, cache, tampered))
        with patch("app.public_publish.time.time", return_value=220):
            result = publish_once(restarted, cache, lambda path: (published / path).read_bytes())
        self.assertIn("Pages confirmed", result)
        self.assertIsNone(restarted.next_batch(221))
        self.assertEqual(git(remote, "rev-parse", "main"), pushed)
        self.assertEqual(git(source, "status", "--short"), "")



    def test_manual_publication_rejects_invalid_messages(self):
        rejected = (
            {"crc_valid": False},
            {"crc_ok": False},
            {"crc_valid": True, "crc_ok": False},
            {"verified": False},
            {"protocol_analysis": {"structure_valid": False}},
            {"protocol_analysis": {"structure_valid": 0}},
            {"application_telemetry": {"identity_status": "mismatch"}},
            {"verification": {"publication_status": "technical_only"}},
        )

        for index, metadata in enumerate(rejected):
            with self.subTest(metadata=metadata):
                message_id = database.save_message({
                    "norad_id": 41557,
                    "satellite_name": "NuSat 1",
                    "captured_at": f"2026-12-07T11:00:{index:02d}Z",
                    "decode_status": "decoded",
                    "payload_hex": "ABCD",
                    "metadata": metadata,
                })

                self.queue.enqueue([message_id])

        self.assertEqual(self.queue.status()["queued"], 0)

    def test_manual_publication_accepts_unknown_crc(self):
        message_id = self.save_message("2026-12-07T12:00:00Z")

        self.queue.enqueue([message_id])

        self.assertEqual(self.queue.status()["queued"], 1)

    def test_manual_publication_rejects_failed_decode(self):
        message_id = self.save_message(
            "2026-12-07T12:01:00Z",
            status="failed",
        )

        with self.assertRaisesRegex(
            ValueError, "Missing or undecoded message IDs"
        ):
            self.queue.enqueue([message_id])

        self.assertEqual(self.queue.status()["queued"], 0)

    def test_auto_publication_rejects_invalid_messages(self):
        self.queue.enroll_new()

        database.create_capture_session({
            "start_at": "2026-12-07T13:00:00Z",
            "end_at": "2026-12-07T13:05:00Z",
            "center_frequency_hz": 437000000,
            "low_hz": 436980000,
            "high_hz": 437020000,
            "bandwidth_hz": 40000,
            "capture_mode": "live",
        }, "verification-session")

        cases = (
            {"crc_valid": False},
            {"crc_ok": False},
            {"verified": False},
            {"protocol_analysis": {"structure_valid": False}},
            {"application_telemetry": {"identity_status": "mismatch"}},
            {"verification": {"publication_status": "technical_only"}},
            {},
        )

        accepted_id = None

        for index, metadata in enumerate(cases):
            message_id = database.save_message({
                "norad_id": 41557,
                "satellite_name": "NuSat 1",
                "captured_at": f"2026-12-07T13:01:{index:02d}Z",
                "frequency_hz": 437000000,
                "decoder": "gr-satellites",
                "decode_status": "decoded",
                "capture_session_key": "verification-session",
                "payload_hex": "ABCD",
                "metadata": metadata,
            })

            if not metadata:
                accepted_id = message_id

        self.queue.enroll_new()

        batch = self.queue.next_batch(10)

        self.assertIsNotNone(batch)

        messages = self.queue.messages(batch["id"])

        self.assertEqual(
            [message["id"] for message in messages],
            [f"msg-{accepted_id}"],
        )


    def test_media_rejections_do_not_starve_queue(self):
        self.queue.enroll_new()

        database.create_capture_session({
            "start_at": "2026-12-21T15:00:00Z",
            "end_at": "2026-12-21T15:10:00Z",
            "center_frequency_hz": 137900000,
            "low_hz": 137800000,
            "high_hz": 138000000,
            "bandwidth_hz": 200000,
            "capture_mode": "live",
        }, "meteor-starvation-test")

        rejected = []

        for index in range(501):
            message_id = database.save_message({
                "norad_id": 59051,
                "satellite_name": "METEOR-M2 4",
                "captured_at": (
                    f"2026-12-21T15:{index // 60:02d}:"
                    f"{index % 60:02d}Z"
                ),
                "frequency_hz": 137900000,
                "decoder": "satdump",
                "protocol": "LRPT",
                "decode_status": "decoded",
                "capture_session_key": "meteor-starvation-test",
                "message_content": f"Invalid image {index}",
                "metadata": {
                    "satellite_media": "invalid-base64!",
                    "vcid5_blocks": 1,
                },
            })
            rejected.append(message_id)

        self.assertEqual(len(set(rejected)), 501)

        accepted = database.save_message({
            "norad_id": 41557,
            "satellite_name": "NuSat 1",
            "captured_at": "2026-12-21T15:09:00Z",
            "frequency_hz": 437000000,
            "decoder": "gr-satellites",
            "decode_status": "decoded",
            "capture_session_key": "meteor-starvation-test",
            "payload_hex": "ABCD",
            "metadata": {},
        })

        self.queue.enroll_new()
        self.assertEqual(self.queue.status()["queued"], 0)

        self.queue.enroll_new()
        self.assertEqual(self.queue.status()["queued"], 1)

        batch = self.queue.next_batch(10)

        self.assertIsNotNone(batch)
        self.assertEqual(
            [m["id"] for m in self.queue.messages(batch["id"])],
            [f"msg-{accepted}"],
        )

        self.queue.confirm(batch["id"])

        # Repair an old image without changing its message ID.
        import base64
        import io
        import json
        from PIL import Image

        image = Image.new("L", (1568, 8), 70)
        image.paste(130, (0, 0, 100, 8))

        output = io.BytesIO()
        image.save(output, format="PNG")

        metadata = {
            "satellite_media": base64.b64encode(
                output.getvalue()
            ).decode("ascii"),
            "vcid5_blocks": 1,
            "image_product": {
                "kind": "msu_mr",
                "channel": 2,
            },
        }

        with self.queue.connect() as connection:
            connection.execute(
                "UPDATE messages SET metadata = ? WHERE id = ?",
                (json.dumps(metadata), rejected[0]),
            )

        self.queue.enroll_new()

        batch = self.queue.next_batch(11)
        self.assertIsNotNone(batch)

        messages = self.queue.messages(batch["id"])

        self.assertEqual(
            [m["id"] for m in messages],
            [f"msg-{rejected[0]}"],
        )

        self.assertIn("_product", messages[0])
        self.assertTrue(messages[0]["media"])


    def save_meteor_media(self, timestamp):
        import base64
        import io
        from PIL import Image

        image = Image.new("L", (1568, 128), 70)
        image.paste(140, (0, 0, 784, 128))

        output = io.BytesIO()
        image.save(output, format="PNG")
        data = output.getvalue()

        message_id = database.save_message({
            "norad_id": 59051,
            "satellite_name": "METEOR-M2 4",
            "captured_at": timestamp,
            "frequency_hz": 137900000,
            "decoder": "satdump",
            "protocol": "LRPT",
            "decode_status": "decoded",
            "message_content": "Verified image",
            "metadata": {
                "satellite_media": base64.b64encode(
                    data
                ).decode("ascii"),
                "vcid5_blocks": 1294,
                "image_product": {
                    "kind": "msu_mr",
                    "channel": 1,
                },
            },
        })

        return message_id, data

    def test_manual_meteor_media_publication(self):
        import base64
        from app.public_publish import prepare_products

        message_id, data = self.save_meteor_media(
            "2026-12-21T16:00:00Z"
        )

        self.queue.enqueue([message_id])
        self.assertEqual(self.queue.status()["queued"], 1)

        batch = self.queue.next_batch(10)
        self.assertIsNotNone(batch)

        messages = self.queue.messages(batch["id"])
        self.assertEqual(len(messages), 1)

        message = messages[0]

        self.assertEqual(
            base64.b64decode(message["_product"], validate=True),
            data,
        )

        public = self.root / "public"
        public.mkdir()

        clean = prepare_products(public, messages)

        self.assertNotIn("_product", clean[0])

        item = clean[0]["media"][0]
        self.assertEqual(
            (public / item["path"]).read_bytes(),
            data,
        )

    def test_corrupted_pending_media_does_not_block_batch(self):
        import json

        for index, corruption in enumerate((
            "missing_payload",
            "invalid_payload",
            "invalid_size",
            "wrong_satellite",
            "missing_media",
        )):
            with self.subTest(corruption=corruption):
                message_id, _ = self.save_meteor_media(
                    f"2026-12-21T16:01:{index:02d}Z"
                )

                self.queue.enqueue([message_id])

                with self.queue.connect() as connection:
                    row = connection.execute(
                        "SELECT message FROM public_publish_queue "
                        "WHERE message_id = ?",
                        (message_id,),
                    ).fetchone()

                    self.assertIsNotNone(row)
                    message = json.loads(row["message"])

                    if corruption == "missing_payload":
                        message.pop("_product")
                    elif corruption == "invalid_payload":
                        message["_product"] = "invalid!"
                    elif corruption == "invalid_size":
                        message["media"][0]["size_bytes"] += 1
                    elif corruption == "wrong_satellite":
                        message["satellite"]["norad_id"] = 41557
                    elif corruption == "missing_media":
                        message.pop("media")

                    connection.execute(
                        "UPDATE public_publish_queue "
                        "SET message = ? WHERE message_id = ?",
                        (json.dumps(message), message_id),
                    )

        accepted = self.save_message(
            "2026-12-21T16:02:00Z"
        )

        self.queue.enqueue([accepted])

        batch = self.queue.next_batch(10)
        self.assertIsNotNone(batch)

        messages = self.queue.messages(batch["id"])

        self.assertEqual(
            [m["id"] for m in messages],
            [f"msg-{accepted}"],
        )

        self.assertEqual(self.queue.status()["queued"], 0)

    def test_pending_media_rejected_after_source_corruption(self):
        import json

        message_id, _ = self.save_meteor_media(
            "2026-12-21T16:03:00Z"
        )

        self.queue.enqueue([message_id])
        self.assertEqual(self.queue.status()["queued"], 1)

        with self.queue.connect() as connection:
            row = connection.execute(
                "SELECT metadata FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()

            metadata = json.loads(row["metadata"])
            metadata["satellite_media"] = "invalid!"

            connection.execute(
                "UPDATE messages SET metadata = ? WHERE id = ?",
                (json.dumps(metadata), message_id),
            )

        self.assertIsNone(self.queue.next_batch(10))
        self.assertEqual(self.queue.status()["queued"], 0)

        with self.queue.connect() as connection:
            original = connection.execute(
                "SELECT id FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()

        self.assertIsNotNone(original)


    def test_meteor_media_end_to_end_pages_verification(self):
        import hashlib
        from app.public_publish import verify_pages

        source = self.root / "source"
        source.mkdir()

        git(source, "init", "-b", "main")
        git(source, "config", "user.name", "Test")
        git(source, "config", "user.email", "test@example.invalid")

        public = source / "web/data/public"

        previous = {
            "id": "demo-1",
            "received_at": "2026-12-07T09:00:00+00:00",
        }

        old_page = write_message_archive(
            public / "messages", [previous]
        )["demo-1"]

        write_json(public / "latest.json", {
            "schema_version": 1,
            "total_messages": 1,
            "messages": [
                {**previous, "archive_page": old_page}
            ],
        })

        git(source, "add", ".")
        git(source, "commit", "-m", "Original archive")

        remote = self.root / "remote.git"
        cache = self.root / "cache.git"

        git(self.root, "clone", "--bare", str(source), str(remote))
        git(self.root, "clone", "--bare", str(remote), str(cache))
        git(cache, "config", "user.name", "Test")
        git(cache, "config", "user.email", "test@example.invalid")

        message_id, original = self.save_meteor_media(
            "2026-12-21T17:00:00Z"
        )

        self.queue.enqueue([message_id])

        def missing(path):
            raise FileNotFoundError("Still deploying")

        with patch("app.public_publish.time.time", return_value=100):
            result = publish_once(self.queue, cache, missing)
            self.assertIn("Waiting for Pages", result)

        batch = self.queue.next_batch(160)
        self.assertIsNotNone(batch)
        self.assertIsNone(batch["confirmed_at"])

        messages = self.queue.messages(batch["id"])

        deployed = self.root / "deployed"
        git(self.root, "clone", str(remote), str(deployed))

        published = deployed / "web/data/public"

        item = messages[0]["media"][0]
        media_path = item["path"]
        actual = (published / media_path).read_bytes()

        self.assertEqual(actual, original)

        self.assertEqual(
            Path(media_path).stem,
            hashlib.sha256(original).hexdigest(),
        )

        self.assertEqual(item["size_bytes"], len(original))

        self.assertEqual(
            (published / "messages" / old_page).read_bytes(),
            (public / "messages" / old_page).read_bytes(),
        )

        receipt = (
            published / "publications" / f"{batch['id']}.json"
        ).read_bytes()

        def read(path):
            return (published / path).read_bytes()

        self.assertTrue(
            verify_pages(read, batch["id"], receipt, messages)
        )

        def tampered(path):
            data = read(path)
            if path == media_path:
                return data[:-8]
            return data

        with self.assertRaises(ValueError):
            verify_pages(
                tampered, batch["id"], receipt, messages
            )

        self.assertEqual(
            self.queue.status()["confirmed"], 0
        )

        pushed = git(remote, "rev-parse", "main")

        with patch("app.public_publish.time.time", return_value=160):
            result = publish_once(self.queue, cache, read)
            self.assertIn("Pages confirmed", result)

        self.assertEqual(
            self.queue.status()["confirmed"], 1
        )

        self.assertEqual(
            git(remote, "rev-parse", "main"), pushed
        )

        self.assertIsNone(self.queue.next_batch(161))


class DashboardPassTests(unittest.TestCase):
    def test_group_before_truncating_and_keep_transmitters_separate(self):
        from app.public_publish import dashboard_passes
        def entry(i, window, rf="0x28"):
            return dict(id=str(i), received_at=f"2026-12-17T10:{i:02d}:00+00:00",
                        satellite={"name":"ORBCOMM"}, telemetry={"satellite_id":rf},
                        pass_window=window, archive_page="original.json")
        groups = dashboard_passes([], [entry(i,[100,200]) for i in range(52)])
        groups = dashboard_passes(groups, [entry(51,[100,200]), entry(52,[101,201]),
                                           entry(53,[100,200],"0x2E"), entry(54,[300,400])])
        self.assertEqual([len(g["items"]) for g in groups], [1,1,53])
        self.assertEqual(groups[-1]["items"][0]["id"], "52")
        self.assertEqual(groups[-1]["items"][-1]["archive_page"], "original.json")

    def test_across_midnight_and_different_bands(self):
        from app.public_publish import dashboard_passes
        entries = [dict(id=str(i), received_at=ts, frequency_hz=hz,
                        satellite={"norad_id":123}, pass_window=[100,200])
                   for i,(ts,hz) in enumerate([("2026-12-16T23:59:59Z",145e6),
                                              ("2026-12-17T00:00:01Z",435e6)])]
        self.assertEqual(len(dashboard_passes([],entries)),1)

    def test_archive_preserves_older_passes_and_late_messages(self):
        from app.public_publish import dashboard_passes
        entries = [dict(id=str(i), received_at=f"2026-12-17T10:{i:02d}:00Z",
                        satellite={"norad_id":123}, pass_window=[i*20,i*20+10])
                   for i in range(12)]
        archive = dashboard_passes([], entries, limit=None)
        self.assertEqual(len(archive),12)
        self.assertEqual(archive[:10],dashboard_passes([],entries))
        updated = dashboard_passes(archive,[dict(entries[0],id="extra")],limit=None)
        self.assertEqual(len(updated),12)
        self.assertEqual(len(updated[-1]["items"]),2)
