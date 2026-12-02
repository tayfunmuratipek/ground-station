import hashlib
import json
from datetime import datetime, timezone

from app.database import (
    create_capture_session,
    get_capture_session,
    update_capture_session_status,
    claim_capture_retry,
)

from app.runtime_planner import RuntimePlanner


class CaptureExecutor:
    """
    Coordinates listening sessions.

    Current implementation is dry-run only.
    It records planned sessions in the database but does not
    communicate with an SDR or modify listening task statuses.
    """

    def __init__(
        self,
        planner=None,
        dry_run=True,
    ):
        self.planner = planner or RuntimePlanner()
        self.dry_run = bool(dry_run)

        if not self.dry_run:
            raise RuntimeError(
                "Real capture is unavailable: SDR hardware "
                "adapter has not been implemented."
            )

    @staticmethod
    def _parse_time(value):
        result = datetime.fromisoformat(value)

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result

    @staticmethod
    def _create_session_key(session):
        identity = {
            "start_at": session["start_at"],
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
                            task.get("transmitters", []),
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

        serialized = json.dumps(
            identity,
            sort_keys=True,
            separators=(",", ":"),
        )

        return hashlib.sha256(
            serialized.encode("utf-8")
        ).hexdigest()

    def execute_once(self, now=None):
        if now is None:
            now = datetime.now(timezone.utc)

        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        plan = self.planner.build_plan(now=now)

        result = {
            "mode": "dry_run",
            "checked_at": now.isoformat(),
            "plan_status": plan["status"],
            "candidate_count": plan["candidate_count"],
            "session": None,
            "session_key": None,
            "database_created": False,
        }

        session = plan.get("session")

        if session is None:
            result["status"] = "idle"
            result["message"] = "No suitable listening session."
            return result

        start_at = self._parse_time(session["start_at"])
        end_at = self._parse_time(session["end_at"])

        result["session"] = session

        if end_at <= start_at:
            result["status"] = "expired"
            result["message"] = "Invalid listening session time range."
            return result

        session_key = self._create_session_key(session)
        result["session_key"] = session_key

        result["database_created"] = create_capture_session(
            session,
            session_key,
        )

        database_session = get_capture_session(session_key)

        if database_session is None:
            raise RuntimeError(
                "Capture session could not be retrieved after creation."
            )

        database_status = database_session["status"]
        result["database_status"] = database_status

        result["retry_claimed"] = False

        if database_status == "failed" and not self.dry_run:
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
                "This session previously failed. Manual retry is required.",
            ),
            "cancelled": (
                "cancelled",
                "This session has been cancelled.",
            ),
            "capturing": (
                "already_capturing",
                "This session is already marked as capturing.",
            ),
            "expired": ("expired", "This session has already expired."),
        }

        if database_status in terminal_statuses:
            result["status"], result["message"] = (
                terminal_statuses[database_status]
            )
            return result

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
                "Listening session is scheduled for the future."
            )
            return result

        if now >= end_at:
            if database_status in {"planned", "waiting"}:
                update_capture_session_status(session_key, "expired")
                database_status = "expired"
                result["database_status"] = database_status

            result["status"] = "expired"
            result["message"] = "Listening session has already ended."
            return result

        result["status"] = "ready"
        result["remaining_seconds"] = round(
            (end_at - now).total_seconds(),
            2,
        )
        result["message"] = (
            "Session is currently eligible for capture. "
            "SDR hardware is not connected."
        )

        return result
