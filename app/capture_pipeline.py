from datetime import datetime, timezone
from app.decoder_context import build_decoder_contexts
from app.capture_segment_manager import CaptureSegmentManager
from app.capture_segment_planner import CaptureSegmentPlanner
from app.iq_storage import IQStorage
from app.simulated_iq_source import SimulatedIQSource


class CapturePipeline:
    """
    Runs a hardware-independent IQ capture pipeline.

    This implementation uses SimulatedIQSource only.
    It does not communicate with SDR hardware.
    """

    def __init__(
        self,
        segment_manager=None,
        iq_storage=None,
        source_factory=None,
        decoder_pipeline=None,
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

    def _decode_recording(
        self,
        recording,
        metadata,
        session_key,
        segment_id,
    ):
        if self.decoder_pipeline is None:
            return []

        contexts = build_decoder_contexts({
            "transmitters": metadata.get("transmitters", []),
        })

        results = []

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
                )
            except Exception as exc:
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

        return results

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
        return self.segment_planner.plan_segments(
            session_metadata
        )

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

        recording = None
        verified = None

        try:
            started_segment = self.segment_manager.start_segment(
                segment_id,
                started_at=started_at.isoformat(),
                sample_rate_hz=metadata["sample_rate_hz"],
                center_frequency_hz=metadata["center_frequency_hz"],
                device_name=metadata["device_name"],
            )

            if not started_segment:
                raise RuntimeError(
                    f"Unable to start capture segment {segment_id}"
                )

            recording = self.iq_storage.write_recording(
                iq_data=source.read_chunks(
                    duration_seconds=capture_duration_seconds,
                ),
                metadata=metadata,
                started_at=started_at,
            )

            verified = self.iq_storage.read_recording(
                recording["iq_file_path"]
            )

            completed_segment = self.segment_manager.complete_segment(
                segment_id,
                ended_at=datetime.now(timezone.utc).isoformat(),
                iq_file_path=verified["iq_file_path"],
                file_size_bytes=verified["file_size_bytes"],
                metadata={
                    "iq_sha256": verified["sha256"],
                    "iq_metadata_file_path": verified.get(
                        "metadata_file_path"
                    ),
                    "iq_verified": True,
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
            file_info = verified or recording or {}

            segment_metadata = {}

            if file_info.get("sha256"):
                segment_metadata["iq_sha256"] = file_info["sha256"]

            if file_info.get("metadata_file_path"):
                segment_metadata["iq_metadata_file_path"] = (
                    file_info["metadata_file_path"]
                )

            segment_metadata["iq_verified"] = verified is not None

            self.segment_manager.fail_segment(
                segment_id,
                error=str(exc),
                ended_at=datetime.now(timezone.utc).isoformat(),
                iq_file_path=file_info.get("iq_file_path"),
                file_size_bytes=file_info.get("file_size_bytes"),
                metadata=segment_metadata,
            )
            raise

    def process_due_segments(
        self,
        session_key,
        now=None,
        source_options=None,
    ):
        """
        Process only planned segments whose scheduled time window
        contains the supplied current time.

        Future and expired segments are left untouched.
        This method never creates segments.
        """

        if not session_key:
            raise ValueError("Capture session key is required")

        if now is None:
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

        for segment in due_segments:
            results.append(
                self._capture_existing_segment(
                    session_key=session_key,
                    segment=segment,
                    source_options=source_options,
                    capture_now=now,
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
        recording = None
        verified = None

        try:
            started_segment = self.segment_manager.start_segment(
                segment_id,
                started_at=started_at.isoformat(),
                sample_rate_hz=metadata["sample_rate_hz"],
                center_frequency_hz=metadata["center_frequency_hz"],
                device_name=metadata["device_name"],
            )

            if not started_segment:
                raise RuntimeError(
                    f"Unable to start capture segment {segment_id}"
                )

            recording = self.iq_storage.write_recording(
                iq_data=source.read_chunks(
                    duration_seconds=duration_seconds,
                ),
                metadata=metadata,
                started_at=started_at,
            )

            verified = self.iq_storage.read_recording(
                recording["iq_file_path"]
            )

            completed_segment = self.segment_manager.complete_segment(
                segment_id,
                ended_at=datetime.now(timezone.utc).isoformat(),
                iq_file_path=verified["iq_file_path"],
                file_size_bytes=verified["file_size_bytes"],
                metadata={
                    "iq_sha256": verified["sha256"],
                    "iq_metadata_file_path": verified.get(
                        "metadata_file_path"
                    ),
                    "iq_verified": True,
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
            file_info = verified or recording or {}

            segment_metadata = {}

            if file_info.get("sha256"):
                segment_metadata["iq_sha256"] = file_info["sha256"]

            if file_info.get("metadata_file_path"):
                segment_metadata["iq_metadata_file_path"] = (
                    file_info["metadata_file_path"]
                )

            segment_metadata["iq_verified"] = verified is not None

            self.segment_manager.fail_segment(
                segment_id,
                error=str(exc),
                ended_at=datetime.now(timezone.utc).isoformat(),
                iq_file_path=file_info.get("iq_file_path"),
                file_size_bytes=file_info.get("file_size_bytes"),
                metadata=segment_metadata,
            )
            raise
