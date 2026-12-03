
from datetime import datetime, timezone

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
    ):
        self.segment_manager = (
            segment_manager or CaptureSegmentManager()
        )
        self.iq_storage = iq_storage or IQStorage()
        self.source_factory = (
            source_factory or SimulatedIQSource
        )
        self.segment_planner = CaptureSegmentPlanner()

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

        session = {
            key: value
            for key, value in session_metadata.items()
            if key != "tasks"
        }

        metadata["session"] = session
        metadata["tasks"] = tasks

        return metadata

    def plan_session(self, session_metadata):
        """Create a segment plan without touching storage or the database."""
        return self.segment_planner.plan_segments(
            session_metadata
        )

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

        segment = self.segment_manager.create_next_segment(
            session_key=session_key,
            sample_rate_hz=metadata["sample_rate_hz"],
            center_frequency_hz=metadata["center_frequency_hz"],
            device_name=metadata["device_name"],
            metadata={
                "source_type": metadata.get("source_type"),
                "sample_format": metadata["sample_format"],
                "norad_id": metadata["norad_id"],
                "satellite_name": metadata["satellite_name"],
                **(
                    {
                        "session": metadata["session"],
                        "tasks": metadata["tasks"],
                    }
                    if session_metadata is not None
                    else {}
                ),
            },
        )

        segment_id = segment["id"]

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
            )

            if not completed_segment:
                raise RuntimeError(
                    f"Unable to complete capture segment {segment_id}"
                )

            return {
                "status": "completed",
                "session_key": session_key,
                "segment": completed_segment,
                "recording": verified,
            }

        except Exception as exc:
            self.segment_manager.fail_segment(
                segment_id,
                error=str(exc),
                ended_at=datetime.now(timezone.utc).isoformat(),
            )
            raise
