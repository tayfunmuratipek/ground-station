import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import database
from app.decoder_context import build_decoder_contexts, installed_contexts
from app.decoder_registry import DecoderRegistry
from app.runtime_planner import RuntimePlanner
from app.special_decoders import register_special


class AudioReview(unittest.TestCase):
    def test_planning_and_mixed_dispatch(self):
        for enabled in (False, True, "false"):
            registry = DecoderRegistry()
            with patch("app.radio_modes.available", return_value=True), patch("shutil.which", return_value="/mock"):
                register_special(registry, audio_review_enabled=enabled)
            planner = RuntimePlanner(decoder_registry=registry)
            tx = dict(norad_id=7, satellite_name="Radio", frequency_type="exact",
                      low_hz=145800000, high_hz=145800000)
            for mode in ("FM", "NFM", "USB", "LSB", "SSB"):
                task = dict(tx, transmitters=[dict(tx, mode=mode)])
                self.assertEqual(planner._has_compatible_decoder(task), enabled is True)
            task["transmitters"].extend([dict(tx,mode="FM SSTV"), dict(tx,mode="APRS")])
            self.assertTrue(planner._has_compatible_decoder(task))
            items = installed_contexts(build_decoder_contexts(task), registry)
            self.assertEqual({i["protocol"] for i in items},
                             {"SSTV","AX25"} | ({"AUDIO"} if enabled is True else set()))
            self.assertIsNotNone(registry.get("direwolf"))
            self.assertIsNotNone(registry.get("cw"))

    def test_default_off(self):
        registry = DecoderRegistry()
        register_special(registry)
        self.assertIsNone(registry.get("audio"))

    def test_only_live_queued_audio_is_retired(self):
        with tempfile.TemporaryDirectory() as root, patch.object(database,"DATABASE_PATH",Path(root)/"test.db"):
            database.initialize_database()
            for session in ("live","dry_run"):
                database.create_capture_session(dict(
                    start_at="2026-12-16T12:00:00Z",end_at="2026-12-16T12:01:00Z",
                    center_frequency_hz=137800000,low_hz=137780000,high_hz=137820000,
                    bandwidth_hz=40000,capture_mode=session),session)
                sid = database.create_capture_segment(session)
                with database.get_connection() as db:
                    for n,(name,state,retry) in enumerate([
                        ("audio","pending",None),("audio","failed","2030-01-01"),
                        ("audio","processing",None),("audio","partial",None),
                        ("cw","pending",None),("satdump","pending",None),("audio","failed",None)]):
                        db.execute("""INSERT INTO decode_jobs
                            (capture_segment_id,capture_session_key,norad_id,decoder_name,
                             status,next_retry_at,signal_key) VALUES (?,?,7,?,?,?,?)""",
                            (sid,session,name,state,retry,str(n)))
            self.assertEqual(database.skip_live_audio_reviews(),2)
            self.assertEqual(database.skip_live_audio_reviews(),0)
            with database.get_connection() as db:
                rows = db.execute("SELECT status,next_retry_at FROM decode_jobs ORDER BY id").fetchall()
                self.assertEqual([r[0] for r in rows[:7]],["unsupported","unsupported","processing",
                                 "partial","pending","pending","failed"])
                self.assertIsNone(rows[1][1])
                self.assertEqual(rows[7][0],"pending")
                self.assertEqual(rows[8][1],"2030-01-01")
