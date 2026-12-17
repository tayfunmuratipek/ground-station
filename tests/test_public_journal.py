from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from app import database
from app.public_journal import snapshot, reason
from app.public_publish import git, publish_journal, publish_cycle, PublicationQueue


class JournalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "station.db"
        setting = patch.object(database, "DATABASE_PATH", self.db)
        setting.start()
        self.addCleanup(setting.stop)
        database.initialize_database()
        self.queue = PublicationQueue(self.db)

    def test_live_only_and_redaction(self):
        data = dict(start_at="2026-12-17T09:00:00+00:00", end_at="2026-12-17T09:05:00+00:00",
                    center_frequency_hz=137800000, low_hz=137780000, high_hz=137820000,
                    bandwidth_hz=40000, capture_mode="live")
        database.create_capture_session(data, "session-private")
        database.create_capture_session(dict(data, capture_mode="dry_run"), "test-private")
        database.create_capture_session(dict(data, start_at="2026-12-15T09:00:00+00:00",
                                             end_at="2026-12-15T09:05:00+00:00"), "old-private")
        with self.queue.connect() as db:
            db.execute("UPDATE capture_sessions SET status='failed',error_message='private /home/secret database is locked'")
        now = datetime(2026,12,17,10,tzinfo=timezone.utc)
        d = snapshot(self.db,now,"online",Mock())
        self.assertEqual(len(d["sessions"]),1)
        self.assertEqual(d["sessions"][0]["error"],"SQLite write contention")
        self.assertNotIn("private",json.dumps(d))
        self.assertNotIn("secret",json.dumps(d))
        self.assertNotIn("secret",reason("secret"))
        self.assertIn("Mobitex",reason("No module named 'tnc_nx'"))

    def test_journal_isolated_fast_forward(self):
        cache, origin = self.root/"cache",self.root/"remote"
        for path in (cache,origin):
            git(self.root,"init","--bare",str(path))
        git(cache,"remote","add","origin",str(origin))
        git(cache,"config","user.name","Test station")
        git(cache,"config","user.email","test@example.org")
        for t in (123,456):
            publish_journal(cache, {"generated":t})
        self.assertEqual(git(origin,"rev-list","--count","live-journal"),"2")
        self.assertEqual(git(origin,"ls-tree","--name-only","live-journal"),"journal.json")
        self.assertEqual(json.loads(git(origin,"show","live-journal:journal.json"))["generated"],456)
        self.assertFalse(git(origin,"branch","--list","main"))

    @patch("app.public_publish.publish_journal")
    @patch("app.public_journal.snapshot")
    @patch("app.public_publish.receiver_status", return_value=("online","up"))
    @patch("app.public_publish.publish_once")
    def test_message_precedes_journal(self, once, health, build, send):
        once.return_value = "Waiting for Pages confirmation of batch"
        publish_cycle(self.queue,self.root,None,Mock())
        build.assert_not_called()
        once.return_value = "idle or waiting for retry"
        publish_cycle(self.queue,self.root,None,Mock())
        send.assert_called_once()
