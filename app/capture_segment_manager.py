
import sqlite3

from app.database import (
    create_capture_segment,
    get_capture_segment,
    get_capture_segments,
    update_capture_segment_status,
)


class CaptureSegmentManager:
    """Manages the lifecycle of IQ recording segments."""

    def create_next_segment(
        self,
        session_key,
        sample_rate_hz=None,
        center_frequency_hz=None,
        device_name=None,
        gain_db=None,
        metadata=None,
        segment_index=None,
    ):
        if not session_key:
            raise ValueError("Capture session key is required")

        if segment_index is not None:
            segment_index = int(segment_index)

        try:
            segment_id = create_capture_segment(
                session_key=session_key,
                segment_index=segment_index,
                sample_rate_hz=sample_rate_hz,
                center_frequency_hz=center_frequency_hz,
                device_name=device_name,
                gain_db=gain_db,
                metadata=metadata,
            )

            return get_capture_segment(segment_id)

        except sqlite3.IntegrityError:
            if segment_index is None:
                raise

            existing_segments = self.get_segments(session_key)

            for segment in existing_segments:
                if segment["segment_index"] == segment_index:
                    return segment

            raise

    def start_segment(
        self,
        segment_id,
        started_at=None,
        sample_rate_hz=None,
        center_frequency_hz=None,
        device_name=None,
        gain_db=None,
        recording_id=None,
    ):
        updated = update_capture_segment_status(
            segment_id,
            "recording",
            started_at=started_at,
            sample_rate_hz=sample_rate_hz,
            center_frequency_hz=center_frequency_hz,
            device_name=device_name,
            gain_db=gain_db,
            recording_id=recording_id,
        )

        if not updated:
            return False

        return get_capture_segment(segment_id)

    def complete_segment(
        self,
        segment_id,
        ended_at=None,
        iq_file_path=None,
        file_size_bytes=None,
        metadata=None,
        recording_id=None,
        started_at=None,
    ):
        updated = update_capture_segment_status(
            segment_id,
            "completed",
            started_at=started_at,
            ended_at=ended_at,
            iq_file_path=iq_file_path,
            file_size_bytes=file_size_bytes,
            metadata=metadata,
            recording_id=recording_id,
        )
        if not updated:
            return False
        return get_capture_segment(segment_id)

    def fail_segment(
        self,
        segment_id,
        error,
        ended_at=None,
        iq_file_path=None,
        file_size_bytes=None,
        metadata=None,
        recording_id=None,
    ):
        updated = update_capture_segment_status(
            segment_id,
            "failed",
            error=error,
            ended_at=ended_at,
            iq_file_path=iq_file_path,
            file_size_bytes=file_size_bytes,
            metadata=metadata,
            recording_id=recording_id,
        )
        if not updated:
            return False
        return get_capture_segment(segment_id)

    def get_segments(self, session_key):
        return get_capture_segments(session_key)

    def cancel_segment(
        self,
        segment_id,
        error=None,
        ended_at=None,
    ):
        updated = update_capture_segment_status(
            segment_id,
            "cancelled",
            error=error,
            ended_at=ended_at,
        )

        if not updated:
            return False

        return get_capture_segment(segment_id)
