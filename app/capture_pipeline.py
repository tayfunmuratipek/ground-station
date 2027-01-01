import json
import logging
import sqlite3
import time
from itertools import chain
from uuid import uuid4
from datetime import datetime, timezone
from app import database
from app.decoder_context import build_decoder_contexts, installed_contexts, with_image_carrier
from app.decoder_registry import DecoderRegistry
from app.capture_segment_manager import CaptureSegmentManager
from app.capture_segment_planner import CaptureSegmentPlanner
from app.iq_storage import IQStorage, IQStorageError
from app.signal_profiles import channel_profile
from app.simulated_iq_source import SimulatedIQSource


logger = logging.getLogger(__name__)


class CapturePipeline:
    """
    Runs a hardware-independent IQ capture pipeline.

    It defaults to simulated IQ unless the caller supplies a source factory.
    """

    def __init__(
        self,
        segment_manager=None,
        iq_storage=None,
        source_factory=None,
        decoder_pipeline=None,
        continuous_capture_limit_seconds=None,
    ):
        self.segment_manager = (
            segment_manager or CaptureSegmentManager()
        )
        self.iq_storage = iq_storage or IQStorage()
        self.source_factory = (
            source_factory or SimulatedIQSource
        )
        self.decoder_pipeline = decoder_pipeline
        if self.decoder_pipeline is not None:
            self.decoder_pipeline.iq_storage = self.iq_storage
        self.segment_planner = CaptureSegmentPlanner()
        self.continuous_capture_limit_seconds = (
            continuous_capture_limit_seconds
        )

    def _decode_recording(
        self,
        recording,
        metadata,
        session_key,
        segment_id,
        *,
        enqueue_only=False,
    ):
        if self.decoder_pipeline is None:
            return []

        transmitters = list(metadata.get("transmitters", []))

        # Expand LRPT candidates only when the verified recording covers
        # their complete channel bandwidth, including a Doppler margin.
        raw = recording.get("metadata", {})
        rate = float(raw.get("sample_rate_hz") or 0)
        center = float(raw.get("center_frequency_hz") or 0)

        if rate >= 1_024_000 and center > 0:
            candidates = (137_100_000, 137_900_000, 137_912_500)
            low = center - rate / 2
            high = center + rate / 2
            expanded = set()

            for transmitter in tuple(transmitters):
                if not isinstance(transmitter, dict):
                    continue

                try:
                    norad = int(transmitter.get("norad_id") or 0)
                    frequency = float(transmitter.get("low_hz") or 0)
                except (TypeError, ValueError):
                    continue

                if norad not in (57166, 59051):
                    continue

                if frequency not in candidates:
                    continue

                for candidate in candidates:
                    if norad in (57166, 59051) and candidate == 137_912_500:
                        continue
                    if not low + 100_000 <= candidate <= high - 100_000:
                        continue

                    key = (norad, candidate)
                    if key in expanded:
                        continue

                    expanded.add(key)

                    transmitters.append(dict(
                        transmitter,
                        frequency_type="exact",
                        low_hz=candidate,
                        high_hz=candidate,
                        modulation="OQPSK",
                        framing="LRPT",
                        mode="LRPT",
                        baudrate=None,
                        transmitter_name=f"METEOR LRPT candidate {candidate}",
                    ))

        contexts = build_decoder_contexts({
            "transmitters": with_image_carrier(transmitters, center, rate),
        })

        contexts = [
            ctx for ctx in contexts
            if not (
                ctx.get("norad_id") in (57166, 59051)
                and ctx.get("protocol") == "LRPT"
                and ctx.get("frequency_hz") == 137912500
            )
        ]

        if raw.get("source_type") == "rtl_sdr" and center > 0 and rate > 0:
            in_band = []
            for context in contexts:
                profile = channel_profile(context)
                half_bandwidth = profile[0] / 2 if profile else 0
                offset = abs(context["frequency_hz"] - center)
                if offset + half_bandwidth < rate / 2:
                    in_band.append(context)
            if contexts and not in_band:
                reason = "No decoder channel fits the recorded IQ band"
                database.record_decode_dispatch_result(segment_id, skipped_reason=reason)
                return [{"status": "unsupported", "error": reason, "messages_saved": 0}]
            contexts = in_band

        registry = getattr(self.decoder_pipeline, "registry", None)
        if enqueue_only and contexts and isinstance(registry, DecoderRegistry):
            contexts = installed_contexts(contexts, registry)
            if not contexts:
                reason = "No matching installed transmitter profile"
                database.record_decode_dispatch_result(segment_id, skipped_reason=reason)
                return [{"status": "unsupported", "error": reason, "messages_saved": 0}]

        if not contexts and metadata.get("transmitters"):
            reason = "No transmitter has an unambiguous decoder context"
            database.record_decode_dispatch_result(segment_id, skipped_reason=reason)
            logger.warning("Decode dispatch skipped for segment %s: %s", segment_id, reason)
            return [{"status": "unsupported", "error": reason, "messages_saved": 0}]

        results = []
        dispatch_error = None
        options = {"enqueue_only": True} if enqueue_only else {}

        # Prioritize the carrier with confirmed local image reception.
        # Keep the other two hypotheses on the same wideband recording.
        if rate >= 1_024_000:
            contexts = sorted(contexts, key=lambda ctx: not (
                ctx.get("protocol") == "LRPT" and ctx.get("frequency_hz") == 137900000
                and ctx.get("norad_id") in (57166, 59051)))
        for context in contexts:
            context["capture_session_key"] = session_key
            context["capture_segment_id"] = segment_id

            try:
                result = self.decoder_pipeline.process_recording(
                    iq_file_path=recording["iq_file_path"],
                    context=context,
                    data_formats=context.get("data_formats"),
                    symbol_rate=context.get("symbol_rate"),
                    track_decode_job=True,
                    **options,
                )
            except Exception as exc:
                dispatch_error = exc
                result = {
                    "status": "failed",
                    "error": str(exc),
                    "messages_saved": 0,
                }

            results.append({
                "norad_id": context["norad_id"],
                "satellite_name": context["satellite_name"],
                **result,
            })

        database.record_decode_dispatch_result(segment_id, dispatch_error)
        return results

    def _recover_locked_iq(self):
        # Never hold the writer lock during file verification.
        with database.get_connection() as db:
            rows = db.execute("""
                SELECT id, capture_session_key, iq_file_path, metadata, file_size_bytes
                FROM capture_segments
                WHERE status='failed' AND error_message LIKE 'database%locked%'
                  AND iq_file_path IS NOT NULL AND file_size_bytes>0
                  AND json_extract(metadata,'$.iq_verified')=1
                  AND NOT EXISTS (SELECT 1 FROM decode_jobs WHERE capture_segment_id=capture_segments.id)
                ORDER BY id DESC LIMIT 20
            """).fetchall()
        for sid, key, path, raw, size in rows:
            try:
                rec = self.iq_storage.read_recording(path)
                meta = json.loads(raw)
                info = rec["metadata"]
                if (not meta.get("iq_sha256") or rec["sha256"] != meta["iq_sha256"]
                        or rec["file_size_bytes"] != size or info.get("capture_segment_id") != sid
                        or info.get("capture_session_key") != key or not info.get("transmitters")):
                    logger.warning("Keeping unmatched locked IQ segment %s", sid)
                    continue
            except (OSError, ValueError, KeyError, IQStorageError):
                logger.exception("Keeping unreadable locked IQ segment %s", sid)
                continue
            with database.get_connection() as db:
                changed = db.execute("""
                    UPDATE capture_segments SET status='completed',
                        metadata=json_set(metadata,'$.decode_dispatch_pending',1,
                                          '$.recovered_capture_error',error_message),
                        error_message=NULL, updated_at=CURRENT_TIMESTAMP
                    WHERE id=? AND status='failed' AND iq_file_path=? AND metadata=?
                      AND NOT EXISTS (SELECT 1 FROM decode_jobs WHERE capture_segment_id=?)
                """, (sid, path, raw, sid)).rowcount
            if changed:
                logger.info("Recovered locked IQ segment %s for dispatch", sid)

    def _complete_verified(self, *args, **kwargs):
        try:
            return self.segment_manager.complete_segment(*args, **kwargs)
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
            logger.warning("Retrying verified IQ completion after SQLite lock")
            time.sleep(0.5)
            return self.segment_manager.complete_segment(*args, **kwargs)

    def recover_pending_decode_dispatches(self, stop_event=None, limit=20):
        if self.decoder_pipeline is None:
            return

        self._recover_locked_iq()
        if (isinstance(self.iq_storage, IQStorage)
                and time.monotonic() >= getattr(self, "_next_partial_scan", 0)):
            self._next_partial_scan = time.monotonic() + 120
            try:
                from app.iq_recovery_segments import recover_one_interrupted
                recover_one_interrupted(self.iq_storage, stop_event)
            except Exception:
                logger.exception("Partial IQ sweep deferred")
        for segment in database.get_pending_decode_dispatches(limit=limit):
            if stop_event is not None and stop_event.is_set():
                break

            segment_id = segment["id"]
            try:
                recording = self.iq_storage.read_recording(segment["iq_file_path"])
                expected_hash = json.loads(segment["metadata"]).get("iq_sha256")
                if not expected_hash or expected_hash != recording["sha256"]:
                    raise IQStorageError("Dispatch IQ checksum differs from completed segment")

                self._decode_recording(
                    recording,
                    recording["metadata"],
                    segment["capture_session_key"],
                    segment_id,
                    enqueue_only=True,
                )
            except Exception as exc:
                logger.warning("Decode dispatch deferred for segment %s: %s", segment_id, exc)
                database.record_decode_dispatch_result(segment_id, exc)


    @staticmethod
    def _build_recording_metadata(source_metadata, session_metadata):
        metadata = dict(source_metadata)

        if session_metadata is None:
            return metadata

        if not isinstance(session_metadata, dict):
            raise TypeError(
                "session_metadata must be a dictionary"
            )

        tasks = session_metadata.get("tasks", [])

        if not isinstance(tasks, list):
            raise TypeError(
                "session_metadata tasks must be a list"
            )

        transmitters = session_metadata.get("transmitters")

        if transmitters is None:
            transmitters = []

            for task in tasks:
                if not isinstance(task, dict):
                    raise TypeError(
                        "Each session task must be a dictionary"
                    )

                task_transmitters = task.get("transmitters", [])

                if not isinstance(task_transmitters, list):
                    raise TypeError(
                        "Task transmitters must be a list"
                    )

                for transmitter in task_transmitters:
                    if not isinstance(transmitter, dict):
                        raise TypeError(
                            "Each transmitter must be a dictionary"
                        )

                    transmitters.append({
                        **transmitter,
                        "norad_id": task.get("norad_id"),
                        "satellite_name": task.get("satellite_name"),
                    })

        if not isinstance(transmitters, list):
            raise TypeError(
                "session_metadata transmitters must be a list"
            )

        if any(
            not isinstance(transmitter, dict)
            for transmitter in transmitters
        ):
            raise TypeError(
                "Each transmitter must be a dictionary"
            )

        session = {
            key: value
            for key, value in session_metadata.items()
            if key not in ("tasks", "transmitters")
        }

        metadata["session"] = session
        metadata["tasks"] = tasks
        metadata["transmitters"] = transmitters

        return metadata

    def plan_session(self, session_metadata):
        """Create a segment plan without touching storage or the database."""
        session = dict(session_metadata)

        if self.continuous_capture_limit_seconds is not None:
            session.setdefault(
                "continuous_capture_limit_seconds",
                self.continuous_capture_limit_seconds,
            )

        return self.segment_planner.plan_segments(session)

    def _write_source_recording(self, source, duration_seconds, **recording_options):
        metadata = recording_options.get("metadata", {})
        if metadata.get("source_type") == "rtl_sdr" and isinstance(self.iq_storage, IQStorage):
            expected_bytes = 2 * int(duration_seconds * metadata["sample_rate_hz"])
            self.iq_storage.check_recording_capacity(expected_bytes)
        chunks = source.read_chunks(duration_seconds=duration_seconds)
        try:
            # Start the IQ clock when the receiver actually delivers samples.
            # SDR startup can take several seconds after the segment is reserved.
            first = next(chunks, None)
            first_iq_at = (getattr(source, "first_iq_at", None)
                           or getattr(source, "retry_started_at", None))
            if first_iq_at is not None:
                recording_options["started_at"] = first_iq_at
            first_iq_latency_ms = getattr(source, "first_iq_latency_ms", None)
            if first_iq_latency_ms is not None:
                recording_options["metadata"] = {
                    **recording_options["metadata"],
                    "first_iq_latency_ms": first_iq_latency_ms,
                }
            if getattr(source, "retry_started_at", None) is not None:
                recording_options["metadata"] = {
                    **recording_options["metadata"],
                    "usb_power_recovered": True,
                }
            iq_data = chain((first,), chunks) if first is not None else chunks
            return self.iq_storage.write_recording(iq_data=iq_data, **recording_options)
        finally:
            close = getattr(chunks, "close", None)
            if close is not None:
                close()

    @staticmethod
    def _segment_source_options(segment, source_options):
        options = dict(source_options or {})
        segment_metadata = segment.get("metadata") or {}

        transmitters = segment_metadata.get("transmitters") or []
        tasks = segment_metadata.get("tasks") or []

        if transmitters:
            transmitter = transmitters[0]
            options.setdefault(
                "norad_id",
                transmitter.get("norad_id", 999999),
            )
            options.setdefault(
                "satellite_name",
                transmitter.get(
                    "satellite_name",
                    "SIMULATED-SATELLITE",
                ),
            )
        elif tasks:
            task = tasks[0]
            options.setdefault(
                "norad_id",
                task.get("norad_id", 999999),
            )
            options.setdefault(
                "satellite_name",
                task.get(
                    "satellite_name",
                    "SIMULATED-SATELLITE",
                ),
            )

        if segment.get("center_frequency_hz") is not None:
            options["center_frequency_hz"] = (
                segment["center_frequency_hz"]
            )

        return options

    def _capture_existing_segment(
        self,
        session_key,
        segment,
        source_options=None,
        capture_now=None,
        *,
        defer_decode=False,
    ):
        segment_id = segment["id"]
        segment_metadata = dict(segment.get("metadata") or {})

        if segment.get("status") != "planned":
            raise ValueError(
                f"Segment {segment_id} is not in planned state"
            )

        duration_seconds = segment_metadata.get(
            "duration_seconds"
        )

        if duration_seconds is None:
            raise ValueError(
                f"Segment {segment_id} has no planned duration"
            )

        duration_seconds = float(duration_seconds)

        if duration_seconds <= 0:
            raise ValueError(
                f"Segment {segment_id} has invalid duration"
            )

        planned_start = segment_metadata.get(
            "planned_start_at"
        )

        if not planned_start:
            raise ValueError(
                f"Segment {segment_id} has no planned start time"
            )

        planned_start_at = IQStorage._utc_datetime(
            planned_start
        )

        started_at = planned_start_at
        capture_duration_seconds = duration_seconds

        if capture_now is not None:
            if capture_now.tzinfo is None:
                capture_now = capture_now.replace(
                    tzinfo=timezone.utc
                )

            capture_now = capture_now.astimezone(timezone.utc)

            planned_end = segment_metadata.get(
                "planned_end_at"
            )

            if not planned_end:
                raise ValueError(
                    f"Segment {segment_id} has no planned end time"
                )

            planned_end_at = IQStorage._utc_datetime(
                planned_end
            )

            remaining_seconds = (
                planned_end_at - capture_now
            ).total_seconds()

            if remaining_seconds <= 0:
                raise ValueError(
                    f"Segment {segment_id} has expired"
                )

            capture_duration_seconds = min(
                duration_seconds,
                remaining_seconds,
            )

            started_at = capture_now

        options = self._segment_source_options(
            segment,
            source_options,
        )

        source = self.source_factory(**options)
        source_metadata = source.get_metadata()

        session_metadata = {
            key: value
            for key, value in segment_metadata.items()
            if key not in (
                "segment_index",
                "duration_seconds",
                "capture_mode",
            )
        }

        metadata = self._build_recording_metadata(
            source_metadata,
            session_metadata,
        )

        recording_id = uuid4().hex
        metadata.update({
            "capture_session_key": session_key,
            "capture_segment_id": segment_id,
        })
        recording = None
        verified = None

        try:
            started_segment = self.segment_manager.start_segment(
                segment_id,
                started_at=started_at.isoformat(),
                sample_rate_hz=metadata["sample_rate_hz"],
                center_frequency_hz=metadata["center_frequency_hz"],
                device_name=metadata["device_name"],
                recording_id=recording_id,
            )

            if not started_segment:
                raise RuntimeError(
                    f"Unable to start capture segment {segment_id}"
                )

            recording = self._write_source_recording(
                source,
                capture_duration_seconds,
                metadata=metadata,
                started_at=started_at,
                recording_id=recording_id,
            )

            verified = self.iq_storage.read_recording(
                recording["iq_file_path"]
            )

            completed_segment = self._complete_verified(
                segment_id,
                started_at=verified["metadata"]["started_at"],
                ended_at=datetime.now(timezone.utc).isoformat(),
                iq_file_path=verified["iq_file_path"],
                file_size_bytes=verified["file_size_bytes"],
                recording_id=recording_id,
                metadata={
                    "iq_sha256": verified["sha256"],
                    "iq_metadata_file_path": verified.get(
                        "metadata_file_path"
                    ),
                    "iq_verified": True,
                    "decode_dispatch_pending": bool(
                        self.decoder_pipeline is not None and metadata.get("transmitters")
                    ),
                },
            )

            if not completed_segment:
                raise RuntimeError(
                    f"Unable to complete capture segment {segment_id}"
                )

            decode_results = []

            # The completed segment is already marked pending, so the worker
            # can enqueue its decode jobs without re-reading IQ on the capture thread.
            if not defer_decode:
                try:
                    decode_results = self._decode_recording(
                        recording=verified,
                        metadata=metadata,
                        session_key=session_key,
                        segment_id=segment_id,
                    )
                except Exception as decode_exc:
                    decode_results = [{
                        "status": "failed",
                        "error": str(decode_exc),
                        "messages_saved": 0,
                    }]

            return {
                "status": "completed",
                "session_key": session_key,
                "segment": completed_segment,
                "recording": verified,
                "decoding": decode_results,
            }

        except Exception as exc:
            self._record_capture_failure(
                segment_id, recording_id, exc,
                verified or recording or getattr(exc, "recording", None),
                verified is not None,
            )
            raise

    def _record_capture_failure(
        self, segment_id, recording_id, error, recording, verified,
    ):
        file_info = recording or {}
        metadata = {"iq_verified": verified}
        if file_info.get("sha256"):
            metadata["iq_sha256"] = file_info["sha256"]
        if file_info.get("metadata_file_path"):
            metadata["iq_metadata_file_path"] = file_info["metadata_file_path"]

        try:
            self.segment_manager.fail_segment(
                segment_id,
                error=str(error),
                iq_file_path=file_info.get("iq_file_path"),
                file_size_bytes=file_info.get("file_size_bytes"),
                metadata=metadata,
                recording_id=recording_id,
            )
        except Exception:
            logger.exception(
                "Could not persist capture failure for segment %s, "
                "recording %s. Capture error: %s",
                segment_id, recording_id, error,
            )

    def recover_interrupted_recordings(self):
        """Attach verified IQ evidence before the interrupted sessions are reset."""
        attempts = {
            recording_id: (segment_id, session_key)
            for segment_id, session_key, recording_id
            in database.get_interrupted_iq_attempts()
        }
        if not attempts:
            return 0

        recovered = 0
        storage_root = self.iq_storage.base_dir.resolve()
        for path in storage_root.rglob("capture_*.iq*"):
            if path.name.endswith(".iq.partial"):
                recording_id = path.name.removeprefix("capture_").removesuffix(".iq.partial")
            elif path.suffix == ".iq":
                recording_id = path.stem.removeprefix("capture_")
            else:
                continue

            if recording_id not in attempts or not path.is_file():
                continue
            if not path.resolve().is_relative_to(storage_root):
                continue

            segment_id, session_key = attempts[recording_id]
            sidecar = path.with_name(f"capture_{recording_id}.json")
            if not sidecar.is_file():
                sidecar = sidecar.with_suffix(".json.partial")

            info = {"iq_verified": False}
            error = "Capture interrupted by restart after IQ was written."
            try:
                if not sidecar.resolve().is_relative_to(storage_root):
                    raise IQStorageError("IQ sidecar is outside the storage directory")
                metadata = json.loads(sidecar.read_text(encoding="utf-8"))
                if not isinstance(metadata, dict) or (
                    metadata.get("capture_segment_id") != segment_id
                    or metadata.get("capture_session_key") != session_key
                    or metadata.get("recording_id") != recording_id
                ):
                    raise IQStorageError("Recording identity does not match the segment")
                info["iq_sha256"] = metadata.get("sha256")
                info["iq_metadata_file_path"] = str(sidecar)
                self.iq_storage.read_recording(path)
                info["iq_verified"] = True
            except (IQStorageError, ValueError, OSError) as exc:
                error = f"Capture interrupted; IQ verification failed: {exc}"

            failed = self.segment_manager.fail_segment(
                segment_id,
                error=error,
                recording_id=recording_id,
                iq_file_path=str(path),
                file_size_bytes=path.stat().st_size,
                metadata=info,
            )
            if failed:
                del attempts[recording_id]
                recovered += 1

        return recovered

    def process_due_segments(
        self,
        session_key,
        now=None,
        source_options=None,
        *,
        defer_decode=False,
    ):
        """
        Process only planned segments whose scheduled time window
        contains the supplied current time.

        Future segments are left untouched and expired segments are cancelled.
        In real-time operation, capture at most one due segment per check.
        """

        if not session_key:
            raise ValueError("Capture session key is required")

        use_wall_clock = now is None
        if use_wall_clock:
            now = datetime.now(timezone.utc)

        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        segments = self.segment_manager.get_segments(session_key)

        due_segments = []
        waiting_count = 0
        expired_count = 0

        for segment in segments:
            if segment.get("status") != "planned":
                continue

            metadata = segment.get("metadata") or {}

            planned_start = metadata.get("planned_start_at")
            planned_end = metadata.get("planned_end_at")

            if not planned_start or not planned_end:
                raise ValueError(
                    "Planned segment is missing its time window"
                )

            start_at = datetime.fromisoformat(planned_start)
            end_at = datetime.fromisoformat(planned_end)

            if start_at.tzinfo is None:
                start_at = start_at.replace(tzinfo=timezone.utc)

            if end_at.tzinfo is None:
                end_at = end_at.replace(tzinfo=timezone.utc)

            if end_at <= start_at:
                raise ValueError(
                    "Planned segment has an invalid time window"
                )

            if now < start_at:
                waiting_count += 1
            elif now >= end_at:
                cancelled_segment = self.segment_manager.cancel_segment(
                    segment["id"],
                    error="Capture segment time window expired before recording.",
                    ended_at=now.isoformat(),
                )

                if cancelled_segment:
                    expired_count += 1
            else:
                due_segments.append(segment)

        due_segments.sort(
            key=lambda segment: segment["segment_index"]
        )

        results = []

        # In real-time operation return after one hardware read so the
        # executor can reconcile failures and plan against a fresh clock.
        if use_wall_clock:
            due_segments = due_segments[:1]
        for segment in due_segments:
            results.append(
                self._capture_existing_segment(
                    session_key=session_key,
                    segment=segment,
                    source_options=source_options,
                    capture_now=now,
                    defer_decode=defer_decode,
                )
            )

        return {
            "status": (
                "processed" if results else "no_due_segments"
            ),
            "session_key": session_key,
            "segments_processed": len(results),
            "segments_waiting": waiting_count,
            "segments_expired": expired_count,
            "results": results,
        }

    def process_planned_segments(
        self,
        session_key,
        source_options=None,
    ):
        """
        Process existing planned segments in segment-index order.

        This method never creates new segments.
        """

        if not session_key:
            raise ValueError("Capture session key is required")

        segments = self.segment_manager.get_segments(session_key)

        planned_segments = [
            segment
            for segment in segments
            if segment.get("status") == "planned"
        ]

        planned_segments.sort(
            key=lambda segment: segment["segment_index"]
        )

        results = []

        for segment in planned_segments:
            result = self._capture_existing_segment(
                session_key=session_key,
                segment=segment,
                source_options=source_options,
            )
            results.append(result)

        return {
            "status": "completed",
            "session_key": session_key,
            "segments_processed": len(results),
            "results": results,
        }

    def capture_segment(
        self,
        session_key,
        duration_seconds=1.0,
        source_options=None,
        session_metadata=None,
    ):
        if not session_key:
            raise ValueError("Capture session key is required")

        source_options = dict(source_options or {})
        source = self.source_factory(**source_options)
        source_metadata = source.get_metadata()

        metadata = self._build_recording_metadata(
            source_metadata,
            session_metadata,
        )

        started_at = datetime.now(timezone.utc)

        segment_metadata = {
            "source_type": metadata.get("source_type"),
            "sample_format": metadata["sample_format"],
            "norad_id": metadata["norad_id"],
            "satellite_name": metadata["satellite_name"],
        }

        if session_metadata is not None:
            segment_metadata.update({
                "session": metadata["session"],
                "tasks": metadata["tasks"],
                "transmitters": metadata["transmitters"],
            })

        segment = self.segment_manager.create_next_segment(
            session_key=session_key,
            sample_rate_hz=metadata["sample_rate_hz"],
            center_frequency_hz=metadata["center_frequency_hz"],
            device_name=metadata["device_name"],
            metadata=segment_metadata,
        )

        segment_id = segment["id"]
        recording_id = uuid4().hex
        metadata.update({
            "capture_session_key": session_key,
            "capture_segment_id": segment_id,
        })
        recording = None
        verified = None

        try:
            started_segment = self.segment_manager.start_segment(
                segment_id,
                started_at=started_at.isoformat(),
                sample_rate_hz=metadata["sample_rate_hz"],
                center_frequency_hz=metadata["center_frequency_hz"],
                device_name=metadata["device_name"],
                recording_id=recording_id,
            )

            if not started_segment:
                raise RuntimeError(
                    f"Unable to start capture segment {segment_id}"
                )

            recording = self._write_source_recording(
                source,
                duration_seconds,
                metadata=metadata,
                started_at=started_at,
                recording_id=recording_id,
            )

            verified = self.iq_storage.read_recording(
                recording["iq_file_path"]
            )

            completed_segment = self._complete_verified(
                segment_id,
                ended_at=datetime.now(timezone.utc).isoformat(),
                iq_file_path=verified["iq_file_path"],
                file_size_bytes=verified["file_size_bytes"],
                recording_id=recording_id,
                metadata={
                    "iq_sha256": verified["sha256"],
                    "iq_metadata_file_path": verified.get(
                        "metadata_file_path"
                    ),
                    "iq_verified": True,
                    "decode_dispatch_pending": bool(
                        self.decoder_pipeline is not None and metadata.get("transmitters")
                    ),
                },
            )

            if not completed_segment:
                raise RuntimeError(
                    f"Unable to complete capture segment {segment_id}"
                )

            decode_results = []

            try:
                decode_results = self._decode_recording(
                    recording=verified,
                    metadata=metadata,
                    session_key=session_key,
                    segment_id=segment_id,
                )
            except Exception as decode_exc:
                decode_results = [{
                    "status": "failed",
                    "error": str(decode_exc),
                    "messages_saved": 0,
                }]

            return {
                "status": "completed",
                "session_key": session_key,
                "segment": completed_segment,
                "recording": verified,
                "decoding": decode_results,
            }

        except Exception as exc:
            self._record_capture_failure(
                segment_id, recording_id, exc,
                verified or recording or getattr(exc, "recording", None),
                verified is not None,
            )
            raise
