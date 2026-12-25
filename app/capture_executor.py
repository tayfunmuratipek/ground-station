import hashlib
import json

from datetime import datetime, timezone
from app.capture_pipeline import CapturePipeline
from app.simulated_iq_source import SimulatedIQSource
from app.database import (
    create_capture_session,
    get_capture_session,
    update_capture_session_status,
    update_listening_task_status,
    complete_capture_session_with_tasks,
    claim_capture_retry,
    schedule_capture_retry,
    get_retryable_capture_sessions,
    get_active_capture_sessions,
    expire_capture_sessions,
    reconcile_capture_segments,
)

from app.runtime_planner import RuntimePlanner
from app.capture_segment_planner import CaptureSegmentPlanner
from app.capture_segment_manager import CaptureSegmentManager


NO_LISTENING_TASK = "No listening task overlaps this capture segment."

class CaptureExecutor:
    """
    Coordinates listening sessions.

    Persists capture sessions and their planned IQ segments.
    """

    def __init__(
        self,
        planner=None,
        segment_planner=None,
        segment_manager=None,
        dry_run=True,
        pipeline=None,
        iq_storage=None,
        continuous_capture_limit_seconds=None,
    ):
        self.planner = planner or RuntimePlanner()
        self.segment_planner = (
            segment_planner or CaptureSegmentPlanner()
        )
        self.segment_manager = (
            segment_manager or CaptureSegmentManager()
        )
        self.continuous_capture_limit_seconds = (
            continuous_capture_limit_seconds
        )

        self.dry_run = bool(dry_run)
        self.capture_mode = "dry_run" if self.dry_run else "live"
        if not self.dry_run and (
            pipeline is None or pipeline.source_factory is SimulatedIQSource
        ):
            raise ValueError("Live capture requires an explicit hardware source")

        self.pipeline = pipeline or CapturePipeline(
            segment_manager=self.segment_manager,
            iq_storage=iq_storage,
        )
    @staticmethod
    def _parse_time(value):
        result = datetime.fromisoformat(value)

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result

    def _process_dry_run_segments(self, session_key, now):
        segments = self.segment_manager.get_segments(session_key)
        processed = 0

        for segment in segments:
            if segment.get("status") != "planned":
                continue

            metadata = segment.get("metadata") or {}
            planned_start = metadata.get("planned_start_at")
            planned_end = metadata.get("planned_end_at")

            if not planned_start or not planned_end:
                continue

            start_at = self._parse_time(planned_start)
            end_at = self._parse_time(planned_end)

            if now < end_at:
                continue

            started = self.segment_manager.start_segment(
                segment["id"],
                started_at=planned_start,
            )

            if not started:
                continue

            completed = self.segment_manager.complete_segment(
                segment["id"],
                ended_at=planned_end,
            )

            if completed:
                processed += 1

        return {
            "mode": "dry_run",
            "segments_processed": processed,
        }

    @staticmethod
    def _create_session_key(session):
        dynamic_transmitter_fields = {
            "doppler_shift_hz",
            "observed_frequency_hz",
            "correction_frequency_hz",
            "radial_velocity_m_s",
            "doppler_timestamp",
            "tracking_status",
            "tuning_frequency_hz",
        }

        def stable_transmitter(transmitter):
            return {
                key: value
                for key, value in transmitter.items()
                if key not in dynamic_transmitter_fields
            }

        identity = {
            "start_at": session.get("window_start_at", session["start_at"]),
            "end_at": session["end_at"],
            "center_frequency_hz": session["center_frequency_hz"],
            "low_hz": session["low_hz"],
            "high_hz": session["high_hz"],
            "tasks": sorted(
                (
                    task.get("norad_id"),
                    task.get("rise_at"),
                    task.get("set_at"),
                    task.get("low_hz"),
                    task.get("high_hz"),
                    json.dumps(
                        sorted(
                            [
                                stable_transmitter(transmitter)
                                for transmitter in task.get(
                                    "transmitters", []
                                )
                            ],
                            key=lambda transmitter: json.dumps(
                                transmitter,
                                sort_keys=True,
                                separators=(",", ":"),
                            ),
                        ),
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                )
                for task in session.get("tasks", [])
            ),
        }

        if session.get("capture_mode") == "live":
            identity["capture_mode"] = "live"

        serialized = json.dumps(
            identity,
            sort_keys=True,
            separators=(",", ":"),
        )

        return hashlib.sha256(
            serialized.encode("utf-8")
        ).hexdigest()

    def _ensure_segment_plan(self, session_key, session):
        """
        Persist the planned segments for a capture session.

        Existing segments are validated and preserved.
        Missing trailing segments are created.
        No IQ recording is performed here.
        """

        plan = self.segment_planner.plan_segments(session)

        planned_segments = plan["segments"]
        existing_segments = self.segment_manager.get_segments(
            session_key
        )

        if len(existing_segments) > len(planned_segments):
            raise RuntimeError(
                "Stored segment count exceeds the current plan."
            )

        for index, existing in enumerate(existing_segments):
            expected = planned_segments[index]
            metadata = existing.get("metadata") or {}

            if (
                metadata.get("planned_start_at")
                != expected["start_at"]
                or metadata.get("planned_end_at")
                != expected["end_at"]
            ):
                raise RuntimeError(
                    "Existing segment metadata does not match "
                    f"the current plan at index {index + 1}."
                )

        created_segments = []

        for segment in planned_segments[len(existing_segments):]:
            metadata = {
                "segment_index": segment["segment_index"],
                "planned_start_at": segment["start_at"],
                "planned_end_at": segment["end_at"],
                "duration_seconds": segment["duration_seconds"],
                "low_hz": segment["low_hz"],
                "high_hz": segment["high_hz"],
                "bandwidth_hz": segment["bandwidth_hz"],
                "tasks": segment["tasks"],
                "transmitters": segment["transmitters"],
                "capture_mode": self.capture_mode,
            }

            created = self.segment_manager.create_next_segment(
                session_key=session_key,
                center_frequency_hz=(
                    segment["center_frequency_hz"]
                ),
                metadata=metadata,
                segment_index=segment["segment_index"],
            )

            if created is None:
                raise RuntimeError(
                    "Unable to create planned capture segment."
                )

            created_segments.append(created)

        stored_segments = self.segment_manager.get_segments(
            session_key
        )

        if len(stored_segments) != len(planned_segments):
            raise RuntimeError(
                "Stored segment count does not match the plan."
            )

        return {
            "segment_count": len(planned_segments),
            "created_count": len(created_segments),
            "segments": stored_segments,
            "plan": plan,
        }

    def execute_once(self, now=None):
        use_wall_clock = now is None
        if use_wall_clock:
            now = datetime.now(timezone.utc)

        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        result = self._execute_once(now=now, use_wall_clock=use_wall_clock)

        result["reconciliation"] = reconcile_capture_segments(
            now=now,
        )

        return result

    def _execute_once(self, now, *, use_wall_clock=False):
        expiration = expire_capture_sessions(now=now)

        result = {
            "mode": self.capture_mode,
            "checked_at": now.isoformat(),
            "sessions_expired": expiration["sessions_expired"],
            "segments_cancelled": expiration["segments_cancelled"],
            "plan_status": "not_run",
            "candidate_count": None,
            "session": None,
            "session_key": None,
            "database_created": False,
            "segment_plan_created": False,
            "segment_count": 0,
            "segments_created": 0,
        }

        session = None
        active_session_key = None
        retry_session_key = None

        active_sessions = get_active_capture_sessions(
            now=now,
            limit=1,
            capture_mode=self.capture_mode,
        )

        if active_sessions:
            active_record = active_sessions[0]
            active_metadata = active_record["metadata"]

            session = {
                "start_at": active_record["planned_start_at"],
                "end_at": active_record["planned_end_at"],
                "center_frequency_hz": active_record[
                    "center_frequency_hz"
                ],
                "low_hz": active_record["low_hz"],
                "high_hz": active_record["high_hz"],
                "bandwidth_hz": active_record["bandwidth_hz"],
                "task_count": active_record["task_count"],
                "satellite_count": active_record["satellite_count"],
                "tasks": active_metadata.get("tasks", []),
                "score": active_metadata.get("score"),
            }

            active_session_key = active_record["session_key"]
            result["resuming_existing_session"] = True

        else:
            retryable_sessions = get_retryable_capture_sessions(
                now=now,
                limit=1,
                capture_mode=self.capture_mode,
            )

            if retryable_sessions:
                retry_record = retryable_sessions[0]
                retry_metadata = retry_record["metadata"]

                session = {
                    "start_at": retry_record["planned_start_at"],
                    "end_at": retry_record["planned_end_at"],
                    "center_frequency_hz": retry_record[
                        "center_frequency_hz"
                    ],
                    "low_hz": retry_record["low_hz"],
                    "high_hz": retry_record["high_hz"],
                    "bandwidth_hz": retry_record["bandwidth_hz"],
                    "task_count": retry_record["task_count"],
                    "satellite_count": retry_record["satellite_count"],
                    "tasks": retry_metadata.get("tasks", []),
                    "score": retry_metadata.get("score"),
                }

                retry_session_key = retry_record["session_key"]
                result["retry_candidate"] = True

        if active_session_key is None and retry_session_key is None:
            plan = self.planner.build_plan(now=now)
            result["plan_status"] = plan["status"]
            result["candidate_count"] = plan["candidate_count"]
            session = plan.get("session")
            if session is not None and not self.dry_run:
                session = {
                    **session,
                    "capture_mode": self.capture_mode,
                    "balance_live_segments": True,
                }

        if session is None:
            result["status"] = "idle"
            result["message"] = (
                "No suitable listening session."
            )
            return result

        start_at = self._parse_time(session["start_at"])
        end_at = self._parse_time(session["end_at"])
        result["session"] = session

        if end_at <= start_at:
            result["status"] = "invalid"
            result["message"] = (
                "Invalid listening session time range."
            )
            return result

        if (
            active_session_key is None
            and retry_session_key is None
            and now >= end_at
        ):
            result["status"] = "expired"
            result["message"] = (
                "New listening session time window "
                "has already ended."
            )
            return result

        session_key = (
            active_session_key
            or retry_session_key
            or self._create_session_key(session)
        )

        result["session_key"] = session_key

        if (
            active_session_key is None
            and retry_session_key is None
        ):
            from app.capture_segment_planner import CaptureSegmentPlanner

            if session.get("continuous_cw") is None:
                session["continuous_cw"] = (
                    CaptureSegmentPlanner().has_cw_transmitter(
                        session
                    )
                )

            if self.continuous_capture_limit_seconds is not None:
                session["continuous_capture_limit_seconds"] = (
                    self.continuous_capture_limit_seconds
                )

            result["database_created"] = create_capture_session(
                session,
                session_key,
            )

        database_session = get_capture_session(session_key)

        if database_session is None:
            if result.get("database_created") is False:
                result["status"] = "deferred"
                result["message"] = (
                    "Capture session creation was declined."
                )
                return result
            raise RuntimeError(
                "Capture session could not be retrieved "
                "after creation."
            )

        # A concurrent planner may already have reserved this same RF window.
        if session.get("window_start_at") and not result["database_created"]:
            start_at = self._parse_time(database_session["planned_start_at"])
            session["start_at"] = start_at.isoformat()
            session["duration_seconds"] = (end_at - start_at).total_seconds()

        database_status = database_session["status"]
        result["database_status"] = database_status
        result["retry_claimed"] = False

        if database_status == "failed":
            if claim_capture_retry(session_key, now=now):
                database_session = get_capture_session(
                    session_key
                )
                database_status = database_session["status"]

                result["database_status"] = database_status
                result["retry_claimed"] = True

        terminal_statuses = {
            "completed": (
                "already_completed",
                "This session has already been completed.",
            ),
            "failed": (
                "failed",
                "This session previously failed. "
                "Manual retry is required.",
            ),
            "cancelled": (
                "cancelled",
                "This session has been cancelled.",
            ),
            "expired": (
                "expired",
                "Listening session has already ended.",
            ),
        }

        if database_status in terminal_statuses:
            result["status"], result["message"] = (
                terminal_statuses[database_status]
            )
            return result

        if now >= end_at and database_status != "capturing":
            for segment in self.segment_manager.get_segments(
                session_key
            ):
                if segment.get("status") == "planned":
                    self.segment_manager.cancel_segment(
                        segment["id"],
                        error="Capture session time window ended.",
                        ended_at=now.isoformat(),
                    )

            final_status = (
                "failed"
                if database_status == "capturing"
                else "expired"
            )

            final_error = (
                "Capture session ended before all segments completed."
                if final_status == "failed"
                else "Capture session time window expired before capture started."
            )

            update_capture_session_status(
                session_key,
                final_status,
                error=final_error,
            )

            result["status"] = final_status
            result["database_status"] = final_status
            result["message"] = final_error
            return result

        # Resume or retry with the layout that was persisted at creation.
        session["continuous_capture_limit_seconds"] = (
            database_session["metadata"].get(
                "continuous_capture_limit_seconds"
            )
        )
        session["continuous_cw"] = database_session["metadata"].get(
            "continuous_cw", False,
        )
        session["continuous_lrpt"] = database_session["metadata"].get("continuous_lrpt", False)
        session["balance_live_segments"] = database_session["metadata"].get(
            "balance_live_segments", False,
        )
        segment_result = self._ensure_segment_plan(
            session_key,
            session,
        )

        result["segment_plan_created"] = True
        result["segment_count"] = (
            segment_result["segment_count"]
        )
        result["segments_created"] = (
            segment_result["created_count"]
        )
        result["segments"] = segment_result["segments"]

        if now < start_at:
            if database_status == "planned":
                update_capture_session_status(
                    session_key,
                    "waiting",
                )

            result["status"] = "waiting"
            result["seconds_until_start"] = round(
                (start_at - now).total_seconds(),
                2,
            )
            result["message"] = (
                "Listening session and capture segments "
                "are scheduled for the future."
            )
            return result

        if database_status in {"planned", "waiting"}:
            update_capture_session_status(
                session_key,
                "capturing",
            )

        result["database_status"] = "capturing"

        try:
            if self.dry_run:
                pipeline_result = self._process_dry_run_segments(
                    session_key,
                    now,
                )
            else:
                # RF windows may group sequential passes with idle intervals.
                if session.get("tasks"):
                    for segment in segment_result["segments"]:
                        metadata = segment.get("metadata") or {}
                        if segment["status"] == "planned" and not (
                            metadata.get("tasks") or metadata.get("transmitters")
                        ):
                            self.segment_manager.cancel_segment(
                                segment["id"], error=NO_LISTENING_TASK,
                                ended_at=now.isoformat(),
                            )
                pipeline_result = self.pipeline.process_due_segments(
                    session_key=session_key,
                    now=None if use_wall_clock else now,
                    defer_decode=True,
                )
        except Exception as exc:

            update_capture_session_status(
                session_key,
                "failed",
                error=str(exc),
            )

            result["retry_scheduled"] = schedule_capture_retry(
                session_key,
                now=now,
            )

            result["status"] = "failed"
            result["database_status"] = "failed"
            result["error"] = str(exc)
            result["message"] = (
                "Capture pipeline failed."
            )
            return result

        segments = self.segment_manager.get_segments(
            session_key
        )

        segments = [
            segment for segment in segments
            if (segment["status"], segment.get("error_message"))
            != ("cancelled", NO_LISTENING_TASK)
        ]

        failed_segments = [
            segment
            for segment in segments
            if segment.get("status") == "failed"
        ]

        if failed_segments:
            error_message = (
                "One or more capture segments failed."
            )

            update_capture_session_status(
                session_key,
                "failed",
                error=error_message,
            )

            result["retry_scheduled"] = schedule_capture_retry(
                session_key,
                now=now,
            )

            result["status"] = "failed"
            result["database_status"] = "failed"
            result["failed_segments"] = len(failed_segments)
            result["message"] = error_message
            return result

        if now >= end_at:
            for segment in segments:
                if segment.get("status") == "planned":
                    self.segment_manager.cancel_segment(
                        segment["id"],
                        error="Capture session time window ended.",
                        ended_at=now.isoformat(),
                    )

            completed_count = sum(
                1
                for segment in segments
                if segment.get("status") == "completed"
            )

            if not segments or completed_count < len(segments):
                final_error = (
                    "Capture session ended before all segments completed."
                )
                update_capture_session_status(
                    session_key,
                    "failed",
                    error=final_error,
                )

                result["status"] = "failed"
                result["database_status"] = "failed"
                result["message"] = final_error
                return result

        completed_count = sum(
            1
            for segment in segments
            if segment.get("status") == "completed"
        )

        pending_count = sum(
            1
            for segment in segments
            if segment.get("status") == "planned"
        )

        if segments and completed_count == len(segments):
            complete_capture_session_with_tasks(
                session_key,
                session.get("tasks", []),
            )

            result["status"] = "completed"
            result["database_status"] = "completed"
            result["message"] = (
                "All capture segments have been completed."
            )
        else:
            result["status"] = "capturing"
            result["database_status"] = "capturing"
            result["message"] = (
                "Capture session is active."
            )

        result["pipeline"] = pipeline_result
        result["segments_completed"] = completed_count
        result["segments_pending"] = pending_count
        result["remaining_seconds"] = round(
            (end_at - now).total_seconds(),
            2,
        )

        return result
