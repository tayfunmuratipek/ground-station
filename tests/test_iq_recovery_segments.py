import tempfile
import unittest

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from app import database
from app.iq_recovery_segments import (
    reserve_recovery_segment,
    RecoverySegmentError,
)


class RecoverySegmentTests(unittest.TestCase):

    def setUp(self):

        root = Path(
            self.enterContext(tempfile.TemporaryDirectory())
        )

        self.enterContext(
            patch.object(
                database,
                "DATABASE_PATH",
                root / "test.db",
            )
        )

        database.initialize_database()

        now = datetime.now(timezone.utc)

        self.session = {
            "start_at": now.isoformat(),
            "end_at": (
                now + timedelta(minutes=5)
            ).isoformat(),
            "center_frequency_hz": 137900000,
            "low_hz": 137000000,
            "high_hz": 138000000,
            "bandwidth_hz": 2000000,
            "tasks": [],
        }

    def prepare(self, key="original", terminal=True):

        database.create_capture_session(
            self.session, key
        )

        database.update_capture_session_status(
            key, "capturing"
        )

        segment_id = database.create_capture_segment(
            key,
            sample_rate_hz=2000000,
            center_frequency_hz=137900000,
        )

        database.update_capture_segment_status(
            segment_id,
            "recording",
            recording_id="original001",
        )

        if terminal:

            database.update_capture_segment_status(
                segment_id,
                "failed",
                recording_id="original001",
                error="Interrupted recording",
            )

            database.update_capture_session_status(
                key, "failed"
            )

        return segment_id

    def reserve(self, segment_id):
        return reserve_recovery_segment(
            segment_id, "original001"
        )

    def test_independent_segment_created(self):

        original = self.prepare()
        recovered = self.reserve(original)

        self.assertNotEqual(original, recovered)

        row = database.get_capture_segment(recovered)

        self.assertEqual(row["segment_index"], 2)
        self.assertEqual(
            row["capture_session_key"], "original"
        )

    def test_original_segment_unchanged(self):

        original = self.prepare()
        before = database.get_capture_segment(original)

        self.reserve(original)

        self.assertEqual(
            database.get_capture_segment(original),
            before,
        )

    def test_reservation_not_ready_for_decode(self):

        recovered = self.reserve(self.prepare())
        row = database.get_capture_segment(recovered)

        self.assertEqual(row["status"], "planned")
        self.assertIsNone(row["iq_file_path"])

        metadata = row["metadata"]

        self.assertEqual(
            metadata["recovery_state"], "reserved"
        )
        self.assertFalse(metadata["iq_verified"])
        self.assertFalse(metadata["decode_dispatch_pending"])
        self.assertFalse(metadata["capture_complete"])

    def test_reservation_is_idempotent(self):

        original = self.prepare()

        self.assertEqual(
            self.reserve(original),
            self.reserve(original),
        )

        self.assertEqual(
            len(database.get_capture_segments("original")),
            2,
        )

    def test_concurrent_reservations_are_idempotent(self):

        original = self.prepare()

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    self.reserve,
                    [original] * 8,
                )
            )

        self.assertEqual(len(set(results)), 1)

        self.assertEqual(
            len(database.get_capture_segments("original")),
            2,
        )

    def test_active_session_rejected(self):

        original = self.prepare(terminal=False)

        with self.assertRaises(RecoverySegmentError):
            self.reserve(original)

    def test_missing_original_rejected(self):

        with self.assertRaises(RecoverySegmentError):
            self.reserve(999999)

    def test_unknown_recording_rejected(self):

        original = self.prepare()

        with self.assertRaises(RecoverySegmentError):
            reserve_recovery_segment(
                original, "unknown001"
            )

    def test_invalid_recording_identity_rejected(self):

        original = self.prepare()

        for value in (
            "", "../recording", None,
            "original_recovered",
        ):
            with self.subTest(value=value):
                with self.assertRaises(RecoverySegmentError):
                    reserve_recovery_segment(
                        original, value
                    )

    def test_invalid_segment_identity_rejected(self):

        for value in (0, -1, True, "1", 1.5):

            with self.subTest(value=value):
                with self.assertRaises(RecoverySegmentError):
                    self.reserve(value)

    def test_cross_segment_ownership_conflict(self):

        first = self.prepare("first")
        second = self.prepare("second")

        self.reserve(first)

        with self.assertRaises(RecoverySegmentError):
            self.reserve(second)

    def test_historical_attempt_can_be_reserved(self):

        original = self.prepare()

        with database.get_connection() as connection:

            connection.execute("""
                UPDATE capture_segments
                SET metadata = json_set(
                    metadata,
                    '$.recording_id', 'successful002',
                    '$.previous_iq_attempts',
                    json(?)
                ),
                status = 'completed'
                WHERE id = ?
            """, (
                '[{"recording_id":"original001"}]',
                original,
            ))

        before = database.get_capture_segment(original)

        recovered = self.reserve(original)

        self.assertNotEqual(original, recovered)

        self.assertEqual(
            database.get_capture_segment(original),
            before,
        )


    def test_reconcile_preserves_recovery_reservation(self):

        original = self.prepare()
        recovered = self.reserve(original)

        before = database.get_capture_segment(recovered)

        database.reconcile_capture_segments(
            datetime.now(timezone.utc) + timedelta(hours=1)
        )

        self.assertEqual(
            database.get_capture_segment(recovered),
            before,
        )

    def test_generic_capture_cannot_claim_recovery(self):

        recovered = self.reserve(self.prepare())

        before = database.get_capture_segment(recovered)

        changed = database.update_capture_segment_status(
            recovered,
            "recording",
            recording_id="unexpected_capture",
        )

        self.assertFalse(changed)

        self.assertEqual(
            database.get_capture_segment(recovered),
            before,
        )

    def test_generic_capture_cannot_cancel_recovery(self):

        recovered = self.reserve(self.prepare())

        before = database.get_capture_segment(recovered)

        changed = database.update_capture_segment_status(
            recovered,
            "cancelled",
        )

        self.assertFalse(changed)

        self.assertEqual(
            database.get_capture_segment(recovered),
            before,
        )

    def test_startup_recovery_preserves_reservation(self):

        recovered = self.reserve(self.prepare())

        before = database.get_capture_segment(recovered)

        database.recover_interrupted_capture_sessions()

        self.assertEqual(
            database.get_capture_segment(recovered),
            before,
        )


    def test_session_with_pending_retry_rejected(self):

        original = self.prepare()

        retry_at = (
            datetime.now(timezone.utc)
            + timedelta(seconds=30)
        ).isoformat()

        with database.get_connection() as connection:

            connection.execute("""
                UPDATE capture_sessions
                SET next_retry_at = ?
                WHERE session_key = 'original'
            """, (retry_at,))

        before = database.get_capture_segment(original)

        with self.assertRaises(RecoverySegmentError):
            self.reserve(original)

        self.assertEqual(
            database.get_capture_segment(original),
            before,
        )

        self.assertEqual(
            len(database.get_capture_segments("original")),
            1,
        )

    def test_completed_recording_cannot_be_reserved(self):

        original = self.prepare()

        with database.get_connection() as connection:

            connection.execute("""
                UPDATE capture_segments
                SET status = 'completed'
                WHERE id = ?
            """, (original,))

        with self.assertRaises(RecoverySegmentError):
            self.reserve(original)

    def interrupted(self, key="original"):
        from app.iq_storage import IQStorage
        from app.iq_recovery_manifest import write_manifest
        self.storage = IQStorage(Path(database.DATABASE_PATH).parent, min_free_bytes=0)
        self.original = self.prepare()
        self.start = datetime.fromisoformat(self.session["start_at"])
        data = dict(norad_id=57166, satellite_name="METEOR-M2 3",
                    sample_rate_hz=2000000, center_frequency_hz=137900000,
                    sample_format="ci8_interleaved", device_name="test SDR",
                    capture_segment_id=self.original, capture_session_key=key,
                    transmitters=[dict(norad_id=57166, satellite_name="METEOR-M2 3",
                                       low_hz=137900000, mode="OQPSK", protocol="LRPT")])
        folder = self.storage._recording_directory(data, self.start)
        self.iq = folder / "capture_original001.iq.partial"
        self.iq.write_bytes(bytes(range(256))*16)
        self.manifest = folder / "capture_original001.recovery.json"
        write_manifest(self.manifest, "original001", data, self.start)
        self.sid = self.reserve(self.original)

    def finish(self):
        from app.iq_recovery_segments import finalize_recovery_segment
        return finalize_recovery_segment(self.storage, self.sid, self.iq, self.manifest)

    def test_finalization_preserves_original_and_dispatches_once(self):
        self.interrupted()
        original = database.get_capture_segment(self.original)
        self.assertTrue(self.finish())
        self.assertFalse(self.finish())
        self.assertEqual(database.get_capture_segment(self.original), original)
        row = database.get_capture_segment(self.sid)
        self.assertEqual(row["started_at"], self.start.isoformat())
        self.assertIsNone(row["ended_at"])
        self.assertTrue(row["metadata"]["iq_verified"])
        self.assertFalse(row["metadata"]["rf_signal_verified"])
        self.assertFalse(row["metadata"]["capture_complete"])
        self.assertEqual(Path(row["iq_file_path"]).read_bytes(), self.iq.read_bytes())
        self.assertEqual([r["id"] for r in database.get_pending_decode_dispatches()], [self.sid])
        database.record_decode_dispatch_result(self.sid)
        self.assertFalse(self.finish())
        self.assertFalse(database.get_pending_decode_dispatches())

    def test_wrong_session_cannot_finalize(self):
        self.interrupted("other")
        with self.assertRaises(RecoverySegmentError):
            self.finish()
        self.assertFalse(database.get_pending_decode_dispatches())

    def test_corrupt_existing_copy_stays_reserved(self):
        from app.iq_recovery_copy import create_recovery_copy
        from app.iq_storage import IQStorageError
        self.interrupted()
        rec = create_recovery_copy(self.storage, self.iq, self.manifest, recovery_segment_id=self.sid)
        Path(rec["iq_file_path"]).write_bytes(bytes(4096))
        with self.assertRaises(IQStorageError):
            self.finish()
        self.assertFalse(database.get_pending_decode_dispatches())
        self.assertEqual(database.get_capture_segment(self.sid)["metadata"]["recovery_state"], "reserved")


    def test_worker_recovers_and_dispatches_only_once(self):
        from app.capture_pipeline import CapturePipeline
        from app.decoder_pipeline import DecoderPipeline
        from app.decoder_registry import DecoderRegistry, DecoderDefinition
        self.interrupted()
        registry = DecoderRegistry()
        registry.register(DecoderDefinition(
            "satdump", protocols={"LRPT"}, modulations={"OQPSK"},
            data_formats={"LRPT"}, supported_norad_ids={57166},
            available=True, decoder=lambda *args: self.fail("unexpected synchronous decode"),
        ))
        pipeline = CapturePipeline(iq_storage=self.storage, decoder_pipeline=DecoderPipeline(
            registry=registry, iq_storage=self.storage))
        pipeline.recover_pending_decode_dispatches()
        pipeline._next_partial_scan = 0
        pipeline.recover_pending_decode_dispatches()
        jobs = database.get_decode_jobs_for_segment(self.sid)
        self.assertEqual(len(jobs), 3)
        self.assertEqual(len({j["signal_key"] for j in jobs}), 3)
        self.assertTrue(all(j["status"] == "pending" and j["decoder_name"] == "satdump" for j in jobs))
        self.assertFalse(database.get_decode_jobs_for_segment(self.original))
        self.assertFalse(database.get_pending_decode_dispatches())
        self.assertFalse(self.iq.exists())

    def test_finalized_partial_cleanup(self):
        from app.iq_recovery_segments import cleanup_finalized_partial

        self.interrupted()
        self.assertTrue(self.finish())

        row = database.get_capture_segment(self.sid)
        recovered = Path(row["iq_file_path"])

        self.assertTrue(cleanup_finalized_partial(
            self.storage, self.manifest))

        self.assertFalse(self.iq.exists())
        self.assertTrue(recovered.exists())
        self.assertTrue(self.manifest.exists())

        self.assertFalse(cleanup_finalized_partial(
            self.storage, self.manifest))

    def test_partial_cleanup_rejects_changed_original(self):
        from app.iq_recovery_segments import cleanup_finalized_partial

        self.interrupted()
        self.assertTrue(self.finish())

        self.iq.write_bytes(bytes(self.iq.stat().st_size))

        self.assertFalse(cleanup_finalized_partial(
            self.storage, self.manifest))

        self.assertTrue(self.iq.exists())

    def test_partial_cleanup_rejects_corrupt_recovery(self):
        from app.iq_recovery_segments import cleanup_finalized_partial

        self.interrupted()
        self.assertTrue(self.finish())

        row = database.get_capture_segment(self.sid)
        recovered = Path(row["iq_file_path"])
        recovered.write_bytes(bytes(recovered.stat().st_size))

        self.assertFalse(cleanup_finalized_partial(
            self.storage, self.manifest))

        self.assertTrue(self.iq.exists())

    def test_partial_cleanup_rejects_reserved_recovery(self):
        from app.iq_recovery_segments import cleanup_finalized_partial

        self.interrupted()

        self.assertFalse(cleanup_finalized_partial(
            self.storage, self.manifest))

        self.assertTrue(self.iq.exists())

    def test_partial_cleanup_rejects_referenced_original(self):
        from app.iq_recovery_segments import cleanup_finalized_partial

        self.interrupted()
        self.assertTrue(self.finish())

        with database.get_connection() as db:
            db.execute("""
                UPDATE capture_segments
                SET iq_file_path=?
                WHERE id=?
            """, (str(self.iq.resolve()), self.original))

        self.assertFalse(cleanup_finalized_partial(
            self.storage, self.manifest))

        self.assertTrue(self.iq.exists())

    def test_busy_receiver_defers_copy(self):
        from app.iq_recovery_segments import recover_one_interrupted
        self.interrupted()
        self.prepare(key="busy", terminal=False)
        self.assertFalse(recover_one_interrupted(self.storage))
        self.assertFalse(database.get_pending_decode_dispatches())


if __name__ == "__main__":
    unittest.main()
