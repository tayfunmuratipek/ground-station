import unittest

from app.telegram_notify import format_message


class TelegramUnverifiedLabelTests(unittest.TestCase):

    def render(self, status):
        return format_message({
            "id": "msg-123",
            "satellite": {
                "name": "TAURUS-1",
                "norad_id": 44530,
            },
            "verification": {
                "publication_status": status,
            },
            "decoded_message": "Packet candidate",
        }, "https://example.com", limit=4000)

    def test_unverified_label(self):
        self.assertIn(
            "⚠️ UNVERIFIED",
            self.render("unverified_eligible"),
        )

    def test_raw_transport_label(self):
        self.assertIn(
            "⚠️ UNVERIFIED · RAW TRANSPORT",
            self.render("raw_transport_eligible"),
        )

    def test_normal_message_unchanged(self):
        self.assertNotIn(
            "UNVERIFIED",
            self.render("legacy_eligible"),
        )


if __name__ == "__main__":
    unittest.main()
