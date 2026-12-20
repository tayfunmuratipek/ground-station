import json
import tempfile
import unittest
from pathlib import Path

from app.public_publish import merge_batch


class RetractionGuardTests(unittest.TestCase):

    def check_registry(self, registry, messages, error):
        with tempfile.TemporaryDirectory() as temp:
            public = Path(temp)
            path = public / "retractions.json"

            path.write_text(json.dumps(registry))
            before = path.read_bytes()

            with self.assertRaisesRegex(ValueError, error):
                merge_batch(public, "test-batch", messages)

            self.assertEqual(path.read_bytes(), before)
            self.assertFalse((public / "messages").exists())

    def test_withdrawn_message(self):
        self.check_registry(
            {
                "schema_version": 1,
                "messages": {
                    "msg-5181": {
                        "reason": "identity_mismatch"
                    }
                }
            },
            [{"id": "msg-5181"}],
            "Withdrawn messages cannot be republished"
        )

    def test_invalid_registry_version(self):
        self.check_registry(
            {"schema_version": 99, "messages": {}},
            [],
            "Invalid retraction registry version"
        )

    def test_invalid_registry_structure(self):
        self.check_registry(
            {"schema_version": 1, "messages": []},
            [],
            "Invalid retraction registry"
        )


if __name__ == "__main__":
    unittest.main()
