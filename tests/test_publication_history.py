import json
import tempfile
import unittest

from pathlib import Path

from app.validate_public_archive import verify_publication_history


class PublicationHistoryTests(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)

        self.public = Path(temp.name)

        self.old = (
            "2026-12-20/page-001-" + "a" * 64 + ".json"
        )

        self.new = (
            "2026-12-20/page-001-" + "b" * 64 + ".json"
        )

    def write(self, name, data):
        path = self.public / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data) + chr(10))

    def receipt(self, messages, batch="test-batch"):
        self.write(f"publications/{batch}.json", {
            "schema_version": 1,
            "batch_id": batch,
            "messages": messages,
        })

    def withdraw(self, *ids):
        self.write("retractions.json", {
            "schema_version": 1,
            "messages": {
                mid: {
                    "reason": "test_retraction",
                    "withdrawn_at": "2026-12-20T20:00:00+00:00",
                }
                for mid in ids
            },
        })

    def verify(self, messages):
        verify_publication_history(self.public, messages)

    def test_valid_history(self):
        self.receipt({"msg-1": self.old})
        self.verify({"msg-1": self.old})

    def test_legacy_orbcomm(self):
        mid = "orbcomm-20261216132730"
        self.receipt({mid: self.old})
        self.verify({mid: self.old})

    def test_valid_retraction(self):
        self.receipt({"msg-1": self.old})
        self.withdraw("msg-1")
        self.verify({})

    def test_valid_relocation(self):
        self.receipt({
            "msg-1": self.old,
            "msg-2": self.old,
        })

        self.withdraw("msg-1")
        self.verify({"msg-2": self.new})

    def test_missing_message_rejected(self):
        self.receipt({"msg-1": self.old})

        with self.assertRaises(ValueError):
            self.verify({})

    def test_unexplained_relocation_rejected(self):
        self.receipt({"msg-1": self.old})

        with self.assertRaises(ValueError):
            self.verify({"msg-1": self.new})

    def test_relocation_to_wrong_date_rejected(self):
        self.receipt({
            "msg-1": self.old,
            "msg-2": self.old,
        })

        self.withdraw("msg-1")

        with self.assertRaises(ValueError):
            self.verify({
                "msg-2": self.new.replace(
                    "2026-12-20", "2026-12-21"
                )
            })

    def test_withdrawn_message_still_indexed(self):
        self.receipt({"msg-1": self.old})
        self.withdraw("msg-1")

        with self.assertRaises(ValueError):
            self.verify({"msg-1": self.old})

    def test_withdrawn_metadata_still_exists(self):
        self.receipt({"msg-1": self.old})
        self.withdraw("msg-1")
        self.write("metadata/msg-1.json", {"id": "msg-1"})

        with self.assertRaises(ValueError):
            self.verify({})

    def test_retraction_without_receipt(self):
        self.receipt({"msg-1": self.old})
        self.withdraw("msg-2")

        with self.assertRaises(ValueError):
            self.verify({"msg-1": self.old})

    def test_duplicate_receipt_rejected(self):
        self.receipt({"msg-1": self.old}, "batch-one")
        self.receipt({"msg-1": self.old}, "batch-two")

        with self.assertRaises(ValueError):
            self.verify({"msg-1": self.old})

    def test_unregistered_message_rejected(self):
        self.receipt({"msg-1": self.old})

        with self.assertRaises(ValueError):
            self.verify({
                "msg-1": self.old,
                "msg-2": self.old,
            })

    def test_invalid_message_id_rejected(self):
        self.receipt({"../unsafe": self.old})

        with self.assertRaises(ValueError):
            self.verify({"../unsafe": self.old})

    def test_invalid_page_path_rejected(self):
        self.receipt({"msg-1": "../../unsafe.json"})

        with self.assertRaises(ValueError):
            self.verify({"msg-1": self.old})

    def test_invalid_registry_schema_rejected(self):
        self.write("retractions.json", {
            "schema_version": 99,
            "messages": {},
        })

        with self.assertRaises(ValueError):
            self.verify({})

    def test_invalid_receipt_schema_rejected(self):
        self.write("publications/test-batch.json", {
            "schema_version": 99,
            "batch_id": "test-batch",
            "messages": {},
        })

        with self.assertRaises(ValueError):
            self.verify({})

    def test_wrong_batch_id_rejected(self):
        self.write("publications/test-batch.json", {
            "schema_version": 1,
            "batch_id": "wrong-batch",
            "messages": {},
        })

        with self.assertRaises(ValueError):
            self.verify({})

    def test_retractions_without_publications(self):
        self.withdraw("msg-1")

        with self.assertRaises(ValueError):
            self.verify({})

    def test_legacy_archive_without_receipts(self):
        self.verify({"msg-1": self.old})

    def test_receipt_not_modified(self):
        self.receipt({
            "msg-1": self.old,
            "msg-2": self.old,
        })

        self.withdraw("msg-1")

        path = self.public / "publications/test-batch.json"
        before = path.read_bytes()

        self.verify({"msg-2": self.new})

        self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
