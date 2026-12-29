import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from app import database
from app.live_iq import reclaim, reclaim_low_space
from app.decoder_context import build_decoder_contexts
from app.ax25_telemetry import information, numeric_telemetry
from app.public_publish import PublicationQueue
from app.public_export import public_telemetry


class LiveIQTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        db = patch.object(database, 'DATABASE_PATH', self.root/'test.db')
        db.start()
        self.addCleanup(db.stop)
        database.initialize_database()
        self.queue = PublicationQueue(database.DATABASE_PATH)
        self.queue.enroll_new()
        database.create_capture_session({
            'start_at':'2026-12-16T12:00:00Z','end_at':'2026-12-16T12:01:00Z',
            'center_frequency_hz':137800000,'low_hz':137780000,'high_hz':137820000,
            'bandwidth_hz':40000,'capture_mode':'live'}, 'session')
        self.sid = database.create_capture_segment('session')
        self.iq = self.root/'capture_demo.iq'
        self.iq.write_bytes(b'12')
        self.iq.with_suffix('.json').write_text(json.dumps({
            'capture_segment_id':self.sid,'file_path':str(self.iq),'sha256':'test'}))
        with database.get_connection() as db:
            db.execute("UPDATE capture_segments SET status='completed',iq_file_path=?,file_size_bytes=2,metadata=?",
                       (str(self.iq),json.dumps({'iq_sha256':'test'})))

    def prepare_finalized_recovery(self):
        jid = database.create_decode_job(
            self.sid, 'session', 123, 'gr-satellites'
        )
        database.claim_decode_job(jid)
        database.finish_decode_job(jid, 'partial')

        with database.get_connection() as db:
            db.execute("""
                UPDATE capture_segments
                SET metadata=json_set(metadata,
                    '$.recovery_state','finalized',
                    '$.iq_verified',1),
                    ended_at=NULL,
                    started_at=datetime('now','-23 hours')
            """)

    def test_locally_received_science_candidate_iq_survives_first_24_hours(self):
        jid = database.create_decode_job(self.sid, 'session', 66756, 'lora')
        database.claim_decode_job(jid)
        database.finish_decode_job(jid, 'partial')
        with database.get_connection() as db:
            db.execute("UPDATE capture_segments SET started_at=datetime('now','-4 hours'), "
                       "ended_at=datetime('now','-3 hours') WHERE id=?", (self.sid,))
        self.assertEqual(reclaim(self.root), 0)
        self.assertTrue(self.iq.exists())
        with database.get_connection() as db:
            db.execute("UPDATE capture_segments SET started_at=datetime('now','-26 hours'), "
                       "ended_at=datetime('now','-25 hours') WHERE id=?", (self.sid,))
        self.assertEqual(reclaim(self.root), 1)

    def test_low_space_can_reclaim_recent_science_iq(self):
        from types import SimpleNamespace
        jid = database.create_decode_job(self.sid, 'session', 66756, 'lora')
        database.claim_decode_job(jid)
        database.finish_decode_job(jid, 'partial')
        with database.get_connection() as db:
            db.execute("UPDATE capture_segments SET started_at=datetime('now','-4 hours'), "
                       "ended_at=datetime('now','-3 hours') WHERE id=?", (self.sid,))
        self.assertEqual(reclaim(self.root), 0)
        with patch('app.live_iq.shutil.disk_usage',
                   return_value=SimpleNamespace(free=29*1024**3)):
            self.assertEqual(reclaim_low_space(self.root, target_bytes=2), 2)
        self.assertFalse(self.iq.exists())

    def test_low_space_reclaims_oldest_finished_iq_only(self):
        from types import SimpleNamespace
        older_id = database.create_capture_segment('session', segment_index=2)
        older = self.root/'capture_older.iq'
        older.write_bytes(b'old')
        older.with_suffix('.json').write_text(json.dumps({
            'capture_segment_id':older_id,'file_path':str(older),'sha256':'older'}))
        for sid in (self.sid, older_id):
            jid = database.create_decode_job(sid, 'session', 123, 'gr-satellites')
            database.claim_decode_job(jid)
            database.finish_decode_job(jid, 'partial')
        with database.get_connection() as db:
            db.execute("UPDATE capture_segments SET started_at=datetime('now','-1 hour') WHERE id=?",
                       (self.sid,))
            db.execute("""UPDATE capture_segments SET status='completed',started_at=datetime('now','-2 hours'),
                       iq_file_path=?,file_size_bytes=3,metadata=? WHERE id=?""",
                       (str(older),json.dumps({'iq_sha256':'older'}),older_id))
        with patch('app.live_iq.shutil.disk_usage', return_value=SimpleNamespace(free=30*1024**3)):
            self.assertEqual(reclaim_low_space(self.root, target_bytes=3), 0)
        with patch('app.live_iq.shutil.disk_usage', return_value=SimpleNamespace(free=29*1024**3)):
            self.assertEqual(reclaim_low_space(self.root, target_bytes=3), 3)
        self.assertFalse(older.exists())
        self.assertTrue(self.iq.exists())

    def test_recovery_copy_survives_completed_job(self):
        self.prepare_finalized_recovery()
        self.assertEqual(reclaim(self.root), 0)
        self.assertTrue(self.iq.exists())

    def test_finalized_recovery_expires_after_24_hours(self):
        self.prepare_finalized_recovery()

        with database.get_connection() as db:
            db.execute("""
                UPDATE capture_segments
                SET started_at=datetime('now','-25 hours')
            """)

        self.assertEqual(reclaim(self.root), 1)
        self.assertFalse(self.iq.exists())

    def test_reserved_recovery_is_protected(self):
        self.prepare_finalized_recovery()

        with database.get_connection() as db:
            db.execute("""
                UPDATE capture_segments
                SET started_at=datetime('now','-25 hours'),
                    metadata=json_set(metadata,
                        '$.recovery_state','reserved')
            """)

        self.assertEqual(reclaim(self.root), 0)
        self.assertTrue(self.iq.exists())

    def test_unverified_recovery_is_protected(self):
        self.prepare_finalized_recovery()

        with database.get_connection() as db:
            db.execute("""
                UPDATE capture_segments
                SET started_at=datetime('now','-25 hours'),
                    metadata=json_set(metadata,'$.iq_verified',0)
            """)

        self.assertEqual(reclaim(self.root), 0)
        self.assertTrue(self.iq.exists())

    def test_expired_recovery_with_pending_job_is_protected(self):
        self.prepare_finalized_recovery()

        with database.get_connection() as db:
            db.execute("""
                UPDATE capture_segments
                SET started_at=datetime('now','-25 hours')
            """)

        database.create_decode_job(
            self.sid, 'session', 124, 'gr-satellites'
        )

        self.assertEqual(reclaim(self.root), 0)
        self.assertTrue(self.iq.exists())

    def test_incomplete_dispatch_and_retries_block_cleanup(self):
        with database.get_connection() as db:
            db.execute("UPDATE capture_segments SET metadata=json_set(metadata,'$.decode_dispatch_pending',1)")
        self.assertEqual(reclaim(self.root),0)
        database.record_decode_dispatch_result(self.sid)
        jid=database.create_decode_job(self.sid,'session',41189,'orbcomm')
        self.assertEqual(reclaim(self.root),0)
        database.claim_decode_job(jid)
        self.assertEqual(reclaim(self.root),0)
        database.finish_decode_job(jid,'failed',error='temporary')
        self.assertEqual(reclaim(self.root),0)
        with database.get_connection() as db:
            db.execute("UPDATE decode_jobs SET status='partial',next_retry_at=NULL")
        self.assertEqual(reclaim(self.root),1)
        self.assertFalse(self.iq.exists())
        self.assertEqual(reclaim(self.root),0)

    def test_review_budget_expiry_and_low_space(self):
        from app.live_iq import review_samples
        from types import SimpleNamespace
        jid=database.create_decode_job(self.sid,'session',123,'gr-satellites')
        database.claim_decode_job(jid)
        database.finish_decode_job(jid,'partial')
        with database.get_connection() as db:
            self.assertEqual(review_samples(db,1),set())
            self.assertEqual(review_samples(db,2),{self.sid})
        with patch("app.live_iq.shutil.disk_usage",return_value=SimpleNamespace(free=30*1024**3)):
            self.assertEqual(reclaim(self.root,review=True),0)
            self.assertTrue(self.iq.exists())
        with database.get_connection() as db:
            db.execute("UPDATE decode_jobs SET completed_at=datetime('now','-25 hours')")
            self.assertEqual(review_samples(db),set())
            db.execute("UPDATE decode_jobs SET completed_at=CURRENT_TIMESTAMP")
        with patch("app.live_iq.shutil.disk_usage",return_value=SimpleNamespace(free=16*1024**3)):
            self.assertEqual(reclaim(self.root,review=True),1)
        with database.get_connection() as db:
            metadata=json.loads(db.execute("SELECT metadata FROM capture_segments").fetchone()[0])
            self.assertEqual(metadata["original_iq_bytes"],2)
            self.assertTrue(metadata["iq_reclaimed_at"])

    def test_review_failed_twenty_four_hour_retention(self):
        from app.live_iq import review_samples

        jid = database.create_decode_job(
            self.sid, 'session', 123, 'gr-satellites'
        )
        database.claim_decode_job(jid)
        database.finish_decode_job(jid, 'failed')

        with database.get_connection() as db:
            db.execute("""
                UPDATE decode_jobs
                SET next_retry_at=NULL,
                    completed_at=datetime('now','-23 hours')
                WHERE id=?
            """, (jid,))

            self.assertEqual(review_samples(db), {self.sid})

            db.execute("""
                UPDATE decode_jobs
                SET completed_at=datetime('now','-25 hours')
                WHERE id=?
            """, (jid,))

            self.assertEqual(review_samples(db), set())

    def test_review_partial_twenty_four_hour_retention(self):
        from app.live_iq import review_samples

        jid = database.create_decode_job(
            self.sid, 'session', 123, 'gr-satellites'
        )
        database.claim_decode_job(jid)
        database.finish_decode_job(jid, 'partial')

        with database.get_connection() as db:
            db.execute("""
                UPDATE decode_jobs
                SET completed_at=datetime('now','-23 hours')
                WHERE id=?
            """, (jid,))

            self.assertEqual(review_samples(db), {self.sid})

            db.execute("""
                UPDATE decode_jobs
                SET completed_at=datetime('now','-25 hours')
                WHERE id=?
            """, (jid,))

            self.assertEqual(review_samples(db), set())

    def test_review_multiple_segments_and_failed_priority(self):
        from app.live_iq import review_samples

        second = database.create_capture_segment('session', segment_index=2)

        with database.get_connection() as db:
            db.execute("""
                UPDATE capture_segments
                SET status='completed',
                    iq_file_path=?,
                    file_size_bytes=2
                WHERE id=?
            """, (str(self.root/'capture_second.iq'), second))

        for sid, status in (
            (self.sid, 'failed'),
            (second, 'partial'),
        ):
            jid = database.create_decode_job(
                sid, 'session', 123, 'gr-satellites'
            )
            database.claim_decode_job(jid)
            database.finish_decode_job(jid, status)

            with database.get_connection() as db:
                db.execute("""
                    UPDATE decode_jobs
                    SET next_retry_at=NULL,
                        completed_at=CURRENT_TIMESTAMP
                    WHERE id=?
                """, (jid,))

        with database.get_connection() as db:
            self.assertEqual(
                review_samples(db, 4), {self.sid, second}
            )
            self.assertEqual(
                review_samples(db, 2), {self.sid}
            )
            self.assertEqual(review_samples(db, 1), set())

    def test_review_counts_segment_bytes_only_once(self):
        from app.live_iq import review_samples

        for decoder in ('gr-satellites', 'cw'):
            jid = database.create_decode_job(
                self.sid, 'session', 123, decoder
            )
            database.claim_decode_job(jid)
            database.finish_decode_job(jid, 'partial')

        with database.get_connection() as db:
            self.assertEqual(review_samples(db, 2), {self.sid})
            self.assertEqual(review_samples(db, 1), set())

    def finished(self):
        jid = database.create_decode_job(self.sid, 'session', 123, 'gr-satellites')
        database.claim_decode_job(jid)
        database.finish_decode_job(jid, 'partial')

    def test_locked_sibling_blocks_both_cleanup_stages(self):
        self.finished()
        jid = database.create_decode_job(self.sid, 'session', 124, 'gr-satellites')
        with database.get_connection() as db:
            db.execute("""UPDATE decode_jobs SET status='failed',attempt_count=1,
                       completed_at=CURRENT_TIMESTAMP,last_error='database is locked' WHERE id=?""",(jid,))
        self.assertEqual(reclaim(self.root),0)
        with database.get_connection() as db:
            db.execute("INSERT INTO iq_unlink_queue VALUES(?,?)",(self.sid,str(self.iq)))
            db.execute("""UPDATE capture_segments SET iq_file_path=NULL,
                       metadata=json_set(metadata,'$.iq_reclaimed_at',CURRENT_TIMESTAMP)""")
        self.assertEqual(reclaim(self.root),0)
        self.assertTrue(self.iq.exists())

    def test_no_dispatch_evidence(self):
        self.assertEqual(reclaim(self.root), 0)
        self.assertTrue(self.iq.exists())

    def test_locked_verified_completion_retries_only_database(self):
        import sqlite3
        from app.capture_pipeline import CapturePipeline
        from unittest.mock import Mock
        pipe = CapturePipeline(iq_storage=Mock(),segment_manager=Mock())
        complete = pipe.segment_manager.complete_segment
        complete.side_effect = [sqlite3.OperationalError("database is locked"),True]
        with patch("app.capture_pipeline.time.sleep"):
            self.assertTrue(pipe._complete_verified(self.sid, recording_id="record"))
        self.assertEqual(complete.call_count,2)
        self.assertEqual(complete.call_args_list[0],complete.call_args_list[1])

    def test_pending_unlink_without_job_is_protected(self):
        self.assertEqual(reclaim(self.root),0)
        with database.get_connection() as db:
            db.execute("INSERT INTO iq_unlink_queue VALUES(?,?)",(self.sid,str(self.iq)))
            db.execute("""UPDATE capture_segments SET iq_file_path=NULL,
                       metadata=json_set(metadata,'$.iq_reclaimed_at',CURRENT_TIMESTAMP)""")
        self.assertEqual(reclaim(self.root),0)
        self.assertTrue(self.iq.exists())

    def test_exhausted_lock_dispatch_resumes_and_survives_repeated_locks(self):
        with database.get_connection() as db:
            db.execute("""UPDATE capture_segments SET metadata=json_set(metadata,
                '$.decode_dispatch_pending',0,'$.decode_dispatch_attempts',3,
                '$.decode_dispatch_error','database is locked')""")
        database.initialize_database()
        for _ in range(5):
            self.assertEqual([x['id'] for x in database.get_pending_decode_dispatches()], [self.sid])
            database.record_decode_dispatch_result(self.sid,'database is locked')
            self.assertFalse(database.get_pending_decode_dispatches())
            with database.get_connection() as db:
                db.execute("UPDATE capture_segments SET metadata=json_remove(metadata,'$.decode_dispatch_retry_at')")
        self.finished()
        self.assertEqual(reclaim(self.root),0)
        database.record_decode_dispatch_result(self.sid)
        self.assertFalse(database.get_pending_decode_dispatches())
        self.assertEqual(reclaim(self.root),1)

    def test_weather_minimum_survives_storage_pressure(self):
        self.finished()
        with database.get_connection() as db:
            db.execute("UPDATE decode_jobs SET decoder_name='satdump',norad_id=59051")
        for age in (None,'-23 hours','-25 hours'):
            with database.get_connection() as db:
                db.execute("UPDATE capture_segments SET ended_at=datetime('now',?)",(age,))
            self.assertEqual(reclaim(self.root,review=True,min_free_bytes=10**16),int(age=='-25 hours'))

    def test_locked_capture_recovery(self):
        from app.capture_pipeline import CapturePipeline
        from unittest.mock import Mock
        with database.get_connection() as db:
            db.execute("UPDATE capture_sessions SET status='failed'")
            db.execute("""UPDATE capture_segments SET status='failed',error_message='database is locked',
                       metadata=json_set(metadata,'$.iq_verified',1)""")
        self.assertEqual(reclaim(self.root), 0)
        self.assertTrue(self.iq.exists())
        pipe = CapturePipeline(iq_storage=Mock())
        rec = dict(metadata=dict(capture_segment_id=self.sid,capture_session_key='session',
                                 transmitters=[{}]),sha256='wrong',file_size_bytes=2)
        pipe.iq_storage.read_recording.return_value=rec
        pipe._recover_locked_iq()
        self.assertFalse(database.get_pending_decode_dispatches())
        rec['sha256']='test'
        pipe._recover_locked_iq()
        pipe._recover_locked_iq()
        self.assertEqual([x['id'] for x in database.get_pending_decode_dispatches()], [self.sid])
        self.assertEqual(reclaim(self.root),0)

    def test_unlink_retry(self):
        self.finished()
        with patch.object(Path,'unlink',side_effect=PermissionError), self.assertLogs('app.live_iq'):
            self.assertEqual(reclaim(self.root),0)
        self.assertTrue(self.iq.exists())
        self.assertEqual(reclaim(self.root),1)

    def test_missing_iq_reference_is_reconciled(self):
        self.finished()
        self.iq.unlink()

        self.assertEqual(reclaim(self.root), 1)

        with database.get_connection() as db:
            row = db.execute("""
                SELECT iq_file_path,file_size_bytes,
                       json_extract(metadata,'$.iq_reclaimed_at')
                FROM capture_segments WHERE id=?
            """, (self.sid,)).fetchone()

        self.assertIsNone(row[0])
        self.assertIsNone(row[1])
        self.assertIsNotNone(row[2])

    def test_missing_iq_with_pending_job_is_protected(self):
        self.finished()

        database.create_decode_job(
            self.sid, 'session', 124, 'gr-satellites'
        )

        self.iq.unlink()

        self.assertEqual(reclaim(self.root), 0)

        with database.get_connection() as db:
            row = db.execute("""
                SELECT iq_file_path FROM capture_segments WHERE id=?
            """, (self.sid,)).fetchone()

        self.assertIsNotNone(row[0])

    def test_missing_iq_without_sidecar_is_protected(self):
        self.finished()

        self.iq.unlink()
        self.iq.with_suffix('.json').unlink()

        self.assertEqual(reclaim(self.root), 0)

        with database.get_connection() as db:
            row = db.execute("""
                SELECT iq_file_path FROM capture_segments WHERE id=?
            """, (self.sid,)).fetchone()

        self.assertIsNotNone(row[0])

    def test_wrong_root(self):
        self.finished()
        folder=self.root/'other'
        folder.mkdir()
        with self.assertLogs('app.live_iq'):
            self.assertEqual(reclaim(folder),0)
        self.assertTrue(self.iq.exists())

    def test_fm110(self):
        tx={'norad_id':41182,'satellite_name':'ORBCOMM FM110','frequency_type':'exact',
            'low_hz':137288000,'high_hz':137288000}
        ctx=build_decoder_contexts({'transmitters':[tx,tx]})
        self.assertEqual([x['frequency_hz'] for x in ctx],[137287500])
        self.assertEqual(build_decoder_contexts({'transmitters':[
            dict(tx,norad_id=53109,satellite_name='GREENCUBE (IO-117)',mode='AFSK',framing='AX.25')]}),[])

    def test_aprs_no_free_text_and_ack_required(self):
        self.assertIsNone(information(b'12'))
        addr=bytes(c<<1 for c in b'DEST  ')+b'\x60'+bytes(c<<1 for c in b'SOURCE')+b'\x61'
        frame=addr+b'\x03\xf0T#025,011,022,033,044,055,01010101private'
        data=numeric_telemetry(information(frame))
        self.assertEqual(data['channels'],[11,22,33,44,55])
        self.assertIsNone(numeric_telemetry(information(frame.replace(b'055',b'999'))))
        database.save_message({'satellite_name':'SAT','norad_id':123,'decoder':'gr-satellites',
            'protocol':'AX25','message_type':'aprs_telemetry','capture_session_key':'session',
            'capture_segment_id':self.sid,'captured_at':'2026-12-16T12:00:05Z',
            'decode_status':'decoded','payload_hex':frame.hex(),'metadata':{'aprs_telemetry':data}})
        self.assertEqual(reclaim(self.root),0)
        self.queue.enroll_new()
        batch=self.queue.next_batch(0)
        msg=self.queue.messages(batch['id'])[0]
        self.assertIn('APRS telemetry',msg['decoded_message'])
        self.assertNotIn('private',str(msg))
        self.assertEqual(reclaim(self.root),0)
        self.queue.confirm(batch['id'])
        self.assertEqual(reclaim(self.root),1)

    def test_audio_publication_and_readback(self):
        import wave
        from app.live_media import collect
        from app.public_publish import merge_batch, prepare_products, verify_pages
        from app.public_export import write_json
        with wave.open(str(self.root/'sample.wav'),'wb') as f:
            f.setparams((1,2,8000,0,'NONE',''))
            f.writeframes(bytes(16000))
        products=collect(self.root,'2026-12-16T12:00:05Z')
        self.assertEqual(len(products),1)
        database.save_message(dict(products[0],satellite_name='SAT',norad_id=123,decoder='gr-satellites',
            protocol='AX25',capture_session_key='session',capture_segment_id=self.sid))
        self.queue.enroll_new()
        batch=self.queue.next_batch(0)['id']
        messages=self.queue.messages(batch)
        public=self.root/'public'
        (public/'messages').mkdir(parents=True)
        write_json(public/'messages/index.json',{'schema_version':2,'pages':[]})
        write_json(public/'latest.json',{'schema_version':1,'messages':[]})
        clean=prepare_products(public,messages)
        self.assertNotIn('_product',clean[0])
        merge_batch(public,batch,clean)
        read=lambda name:(public/name).read_bytes()
        self.assertTrue(verify_pages(read,batch,read('publications/'+batch+'.json'),messages))
        self.assertEqual(reclaim(self.root),0)
        self.queue.confirm(batch)
        self.assertEqual(reclaim(self.root),1)

    def test_uhf_window(self):
        from app.runtime_planner import RuntimePlanner
        from datetime import datetime,timezone,timedelta
        now=datetime.now(timezone.utc)
        planner=RuntimePlanner(uhf_until=now+timedelta(hours=1))
        with patch('app.runtime_planner.get_listening_tasks_in_window',return_value=[{'center_frequency_hz':137800000}]),patch('app.runtime_planner.get_active_capture_task_keys',return_value=set()):
            self.assertIsNone(planner.build_plan(now)['session'])

    def test_new_products_stay_private_until_validated(self):
        for decoder, protocol, kind, meta in (
            ("cw","CW","morse_candidate",{"verified":False}),
            ("lora","LORA","lora_frame",{"crc_valid":False,"sf":7,"length":5,"bandwidth_hz":125000}),
            ("lora","LORA","lora_frame",{"crc_valid":True,"sf":7,"length":5,"bandwidth_hz":125000}),
            ("gr-satellites","AX100","satellite_measurements",{"satellite_measurements":{"eps.voltage":3.75}}),
        ):
            database.save_message(dict(satellite_name="SAT",norad_id=123,decoder=decoder,
                protocol=protocol, message_type=kind, capture_session_key="session",
                capture_segment_id=self.sid,captured_at="2026-12-16T12:00:05Z",
                decode_status="decoded",message_content="private",metadata=meta))
        self.assertEqual(reclaim(self.root),0)
        self.queue.enroll_new()
        batch=self.queue.next_batch(0)["id"]
        messages=self.queue.messages(batch)
        self.assertEqual(len(messages),2)
        self.assertIn("CRC verified",str(messages))
        self.assertIn("3.75",str(messages))
        self.assertNotIn("private",str(messages))
        self.assertEqual(reclaim(self.root),0)
        self.queue.confirm(batch)
        self.assertEqual(reclaim(self.root),1)

    def test_image_modes(self):
        from app.public_export import public_telemetry
        png = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAABCAAAAADRSSBWAAAAC0lEQVR4nGOsYAAAAPYAeuF8cZQAAAAASUVORK5CYII="
        for decoder, protocol in [("satdump","LRPT"),("sstv","SSTV")]:
            row = dict(decoder=decoder,protocol=protocol,metadata=json.dumps({"satellite_media":png}))
            if decoder == "satdump":
                self.assertIsNone(public_telemetry(row))
            else:
                self.assertEqual(public_telemetry(row)["file"]["label"],"Image")
            row["metadata"] = json.dumps({"satellite_media":png[:-4]})
            self.assertIsNone(public_telemetry(row))


class TerminalReview(unittest.TestCase):
    setUp = LiveIQTest.setUp

    def test_retired_audio_and_pending_dispatch(self):
        jid = database.create_decode_job(self.sid, 'session', 123, 'audio')
        database.skip_live_audio_reviews()
        with database.get_connection() as db:
            db.execute("UPDATE capture_segments SET metadata=json_set(metadata,'$.decode_dispatch_pending',1)")
        self.assertEqual(reclaim(self.root),0)
        database.record_decode_dispatch_result(self.sid)
        with database.get_connection() as db:
            db.execute("UPDATE decode_jobs SET last_error='database is locked' WHERE id=?",(jid,))
        self.assertEqual(reclaim(self.root),0)
        with database.get_connection() as db:
            db.execute("UPDATE decode_jobs SET last_error=NULL WHERE id=?",(jid,))
        self.assertEqual(reclaim(self.root),1)
        self.assertFalse(self.iq.exists())

    def test_no_jobs_or_pending_sibling(self):
        self.assertEqual(reclaim(self.root),0)
        database.create_decode_job(self.sid,'session',123,'audio')
        database.skip_live_audio_reviews()
        database.create_decode_job(self.sid,'session',123,'cw')
        self.assertEqual(reclaim(self.root),0)
        self.assertTrue(self.iq.exists())
