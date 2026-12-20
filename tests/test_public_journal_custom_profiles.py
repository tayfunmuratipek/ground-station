import unittest
from pathlib import Path
from unittest.mock import patch

from app.public_journal import live_planner


class PublicJournalCustomProfilesTests(unittest.TestCase):

    def setUp(self):
        live_planner.cache_clear()
        self.addCleanup(live_planner.cache_clear)

    def test_custom_profile_directory(self):
        with patch(
            "app.gr_satellites_decoder.register_gr_satellites_decoder"
        ) as register:

            live_planner()

            register.assert_called_once()

            directory = Path(
                register.call_args.kwargs[
                    "custom_profile_directory"
                ]
            )

            self.assertTrue(directory.is_dir())
            self.assertTrue(
                (directory / "SAMSAT-IONOSPHERE.yml").is_file()
            )
            self.assertTrue(
                (directory / "FORESAIL-1-PRIME.yml").is_file()
            )


if __name__ == "__main__":
    unittest.main()
