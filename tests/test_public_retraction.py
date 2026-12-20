import json
import tempfile
import unittest
from pathlib import Path

from app.public_retraction import retract
from app.public_publish import digest, load_index, page_messages


class PublicRetractionTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.public = Path(self.temp.name) / "public"
        self.public.mkdir()
        archive = self.public / "messages"
        archive.mkdir()

        date = "2026-12-20"
        (archive / date).mkdir()

        def write(path, value):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(value, indent=2) + "\n",
                encoding="utf-8",
            )

        def message(mid, satellite, received_at):
            return {
                "id": mid,
                "satellite_name": satellite,
                "received_at": received_at,
            }

        target = message(
            "msg-5181", "FOSSASAT-2E24",
            "2026-12-20T11:34:06+00:00",
        )

        correct = message(
            "msg-5182", "FOSSASAT-2E18",
            "2026-12-20T11:34:07+00:00",
        )

        unrelated = message(
            "msg-6000", "CONNECTA T1.2",
            "2026-12-20T12:00:00+00:00",
        )

        pages = []
        locations = {}

        for number, messages in enumerate(
            ([target, correct], [unrelated]), start=1
        ):
            data = (
                json.dumps({
                    "schema_version": 1,
                    "date": date,
                    "messages": messages,
                }, indent=2) + "\n"
            ).encode()

            path = f"{date}/page-{number:03d}-{digest(data)}.json"

            (archive / path).write_bytes(data)

            pages.append({
                "path": path,
                "count": len(messages),
            })

            for item in messages:
                locations[item["id"]] = path

        write(archive / "index.json", {
            "schema_version": 2,
            "pages": pages,
        })

        items = [
            {**item, "archive_page": locations[item["id"]]}
            for item in (unrelated, correct, target)
        ]

        passes = [
            {
                "identity": item["satellite_name"],
                "items": [item],
            }
            for item in items
        ]

        write(self.public / "passes.json", {
            "schema_version": 1,
            "passes": passes,
        })

        write(self.public / "latest.json", {
            "schema_version": 1,
            "messages": items,
            "receptions": items,
            "total_messages": 3,
            "total_passes": 3,
            "total_satellites": 3,
            "latest_passes": passes,
        })

        write(self.public / "publications/test-batch.json", {
            "schema_version": 1,
            "batch_id": "test-batch",
            "messages": locations,
        })

        for item in items:
            write(
                self.public / "metadata" / f"{item['id']}.json",
                {"id": item["id"]},
            )

        self.before = json.loads(
            (self.public / "latest.json").read_text()
        )

        self.original_ids = self.archive_ids()

        self.original_locations = locations

        self.receipts = {
            path.name: path.read_bytes()
            for path in (self.public / "publications").glob("*.json")
        }

        self.result = retract(
            self.public,
            ["msg-5181"],
            "fossasat_payload_identity_mismatch",
        )

        self.after = json.loads(
            (self.public / "latest.json").read_text()
        )

    def archive_ids(self):
        archive = self.public / "messages"

        index = load_index(
            (archive / "index.json").read_bytes()
        )

        ids = set()

        for path, entry in index.items():
            messages = page_messages(
                path, (archive / path).read_bytes()
            )

            self.assertEqual(len(messages), entry["count"])

            for message in messages:
                self.assertNotIn(message["id"], ids)
                ids.add(message["id"])

        return ids

    def test_only_target_removed(self):
        self.assertEqual(
            self.archive_ids(),
            self.original_ids - {"msg-5181"}
        )

    def test_correct_message_preserved(self):
        self.assertIn("msg-5182", self.archive_ids())

    def test_message_counter(self):
        self.assertEqual(
            self.after["total_messages"],
            self.before["total_messages"] - 1
        )

    def test_pass_counter(self):
        self.assertEqual(
            self.after["total_passes"],
            self.before["total_passes"] - 1
        )

    def test_satellite_counter(self):
        self.assertEqual(
            self.after["total_satellites"],
            self.before["total_satellites"] - 1
        )

    def test_receipts_preserved(self):
        for name, content in self.receipts.items():
            self.assertEqual(
                (self.public / "publications" / name).read_bytes(),
                content
            )

    def test_metadata_removed(self):
        self.assertFalse(
            (self.public / "metadata/msg-5181.json").exists()
        )

    def test_retraction_registry(self):
        registry = json.loads(
            (self.public / "retractions.json").read_text()
        )

        self.assertIn("msg-5181", registry["messages"])

    def test_pass_references(self):
        archive = self.public / "messages"

        index = load_index(
            (archive / "index.json").read_bytes()
        )

        ids = self.archive_ids()

        passes = json.loads(
            (self.public / "passes.json").read_text()
        )["passes"]

        for group in passes:
            for item in group["items"]:
                self.assertIn(item["id"], ids)
                self.assertIn(item["archive_page"], index)


if __name__ == "__main__":
    unittest.main()
