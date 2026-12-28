from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from app import database
from app.public_journal import snapshot, reason, journal_name
from app.public_publish import git, publish_journal, publish_cycle, PublicationQueue


class JournalTests(unittest.TestCase):
    def test_science_names_are_marked_only_in_journal(self):
        self.assertEqual(journal_name("PRETTY", 58023), "PRETTY · SCIENCE")
        self.assertEqual(journal_name("METEOR-M2 4", 59051), "METEOR-M2 4 · SCIENCE")
        self.assertEqual(journal_name("FUNcube-1", 39444), "FUNcube-1 · SCIENCE")
        self.assertEqual(journal_name("CONNECTA T1.2", 55012), "CONNECTA T1.2")
        self.assertEqual(journal_name("ORBCOMM FM110", 41182), "ORBCOMM FM110")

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

    @patch("app.public_journal.pass_bearings", return_value=[2, 134])
    def test_result_includes_recorded_pass_and_predicted_direction(self, bearings):
        now = datetime.now(timezone.utc)
        rise = (now - timedelta(minutes=2)).isoformat()
        setting = (now + timedelta(minutes=3)).isoformat()
        database.create_capture_session({
            "start_at": rise, "end_at": setting,
            "center_frequency_hz": 137800000, "low_hz": 137780000,
            "high_hz": 137820000, "bandwidth_hz": 40000,
            "capture_mode": "live",
        }, "pass-session")
        database.save_satellite_passes([{
            "norad_id": 41189, "satellite": "ORBCOMM FM116",
            "rise": rise, "set": setting, "max_elevation_deg": 29.6,
        }])
        message_id = database.save_message({
            "norad_id": 41189, "satellite_name": "ORBCOMM FM116",
            "captured_at": now.isoformat(), "capture_session_key": "pass-session",
            "frequency_hz": 137800000, "decoder": "orbcomm", "protocol": "ORBCOMM",
            "decode_status": "decoded", "metadata": {},
        })
        data = snapshot(self.db, now, "online", Mock(), config_path="/test/config.json")
        result = next(r for r in data["results"] if r["id"] == message_id)
        self.assertEqual(result["pass"], {
            "arrival": rise, "departure": setting, "peak": 29.6,
            "from": "North", "to": "South East",
        })
        bearings.assert_called_once()

    def test_fallback_is_counted_once_and_context_is_preserved(self):
        now = datetime.now(timezone.utc)
        data = dict(start_at="2026-12-17T09:00:00+00:00", end_at="2026-12-17T09:05:00+00:00",
                    center_frequency_hz=137800000, low_hz=137780000, high_hz=137820000,
                    bandwidth_hz=40000, capture_mode="live")
        database.create_capture_session(data, "session")
        sid = database.create_capture_segment("session")
        jid = database.create_decode_job(sid,"session",123,"gr-satellites",
                                         decode_context={"context":{"protocol":"AX25"}})
        database.claim_decode_job(jid)
        self.assertTrue(database.finish_decode_job(jid, "decoded", fallback_engine="direwolf"))
        metrics = snapshot(self.db,datetime.now(timezone.utc),"online",Mock())["decoders"]
        self.assertEqual(metrics["direwolf"]["decoded"],1)
        self.assertEqual(metrics["gr-satellites"]["partial"],1)
        with self.queue.connect() as db:
            ctx = db.execute("SELECT decode_context FROM decode_jobs").fetchone()[0]
        self.assertEqual(json.loads(ctx),{"context":{"protocol":"AX25"}})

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


class MetricsTests(unittest.TestCase):
    def test_denominator_and_fallback(self):
        from app.public_journal import decoder_metrics
        base = dict(decoder="gr-satellites", status="decoded", done=99999, retry=None, error=None)
        metrics = decoder_metrics([base,dict(base, fallback="direwolf"),
            dict(base, status="failed", retry=100100), dict(base,done=1),
            dict(base,status="failed",error="Processing error")],100000)
        gr = metrics["gr-satellites"]
        self.assertEqual((gr["decoded"],gr["finished"],gr["open"],gr["percent"]),(1,3,1,33.3))
        self.assertEqual(metrics["direwolf"]["percent"],100)
        self.assertIsNone(metrics["sstv"]["percent"])
        self.assertEqual(gr["reasons"],{"No valid frame":1,"Processing error":1})
