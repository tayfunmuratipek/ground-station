from datetime import datetime, timedelta, timezone


DEFAULT_SEGMENT_DURATION_SECONDS = 60
MAX_CONTINUOUS_DURATION_SECONDS = 1200


def continuous_capture_limit(sample_rate_hz):
    from app.rtl_sdr_iq_source import RtlSdrIQSource

    if type(sample_rate_hz) is not int or sample_rate_hz <= 0:
        raise ValueError("Invalid SDR sample rate")

    limit = min(
        MAX_CONTINUOUS_DURATION_SECONDS,
        RtlSdrIQSource.MAX_COMPLEX_SAMPLES // sample_rate_hz,
    )

    if limit < 1:
        raise ValueError("SDR sample rate exceeds capture limits")

    return limit


class CaptureSegmentPlanner:
    """Splits an RF capture session into consecutive IQ segments."""

    def __init__(
        self,
        segment_duration_seconds=DEFAULT_SEGMENT_DURATION_SECONDS,
    ):
        self.segment_duration_seconds = int(
            segment_duration_seconds
        )

        if self.segment_duration_seconds <= 0:
            raise ValueError(
                "Segment duration must be positive"
            )

    @staticmethod
    def _parse_time(value, field_name):
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"{field_name} must be a non-empty ISO timestamp"
            )

        try:
            result = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(
                f"Invalid {field_name} timestamp"
            ) from exc

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result.astimezone(timezone.utc)

    def has_cw_transmitter(self, session, *, parsed_tasks=None):
        from app.decoder_context import build_decoder_contexts

        start_at = self._parse_time(
            session["start_at"], "start_at"
        )
        end_at = self._parse_time(
            session["end_at"], "end_at"
        )

        if parsed_tasks is None:
            parsed_tasks = [
                (
                    task,
                    self._parse_time(
                        task.get("visible_start") or task.get("rise_at"),
                        "task rise_at",
                    ),
                    self._parse_time(
                        task.get("visible_end") or task.get("set_at"),
                        "task set_at",
                    ),
                )
                for task in session.get("tasks", [])
            ]

        transmitters = [
            {
                "norad_id": task.get("norad_id"),
                "satellite_name": task.get("satellite_name"),
                **transmitter,
            }
            for task, rise_at, set_at in parsed_tasks
            if rise_at < end_at and set_at > start_at
            for transmitter in task.get("transmitters", [])
            if isinstance(transmitter, dict)
        ]

        return any(
            context["protocol"] == "CW"
            for context in build_decoder_contexts({
                "transmitters": transmitters,
            })
        )

    def plan_segments(self, session):
        if not isinstance(session, dict):
            raise TypeError("Session must be a dictionary")

        start_at = self._parse_time(
            session.get("start_at"),
            "start_at",
        )
        end_at = self._parse_time(
            session.get("end_at"),
            "end_at",
        )

        if end_at <= start_at:
            raise ValueError(
                "Session end must be after session start"
            )

        tasks = session.get("tasks", [])

        if not isinstance(tasks, list):
            raise TypeError("Session tasks must be a list")

        parsed_tasks = []

        for task in tasks:
            if not isinstance(task, dict):
                raise TypeError("Each task must be a dictionary")

            rise_at = self._parse_time(
                task.get("visible_start") or task.get("rise_at"),
                "task rise_at",
            )
            set_at = self._parse_time(
                task.get("visible_end") or task.get("set_at"),
                "task set_at",
            )

            if set_at <= rise_at:
                raise ValueError(
                    "Task set_at must be after rise_at"
                )

            parsed_tasks.append(
                (task, rise_at, set_at)
            )

        segment_span = timedelta(seconds=self.segment_duration_seconds)
        session_span = end_at - start_at
        continuous_cw = session.get("continuous_cw")

        if continuous_cw is None:
            continuous_cw = self.has_cw_transmitter(
                session, parsed_tasks=parsed_tasks
            )

        if session.get("continuous_lrpt") or continuous_cw:
            limit = session.get("continuous_capture_limit_seconds")

            if limit is None:
                # Preserve the layout of previously persisted sessions.
                if session_span <= timedelta(minutes=20):
                    segment_span = session_span
            else:
                if (
                    type(limit) is not int
                    or not 1 <= limit <= MAX_CONTINUOUS_DURATION_SECONDS
                ):
                    raise ValueError("Invalid continuous capture limit")

                segment_span = min(
                    session_span,
                    timedelta(seconds=limit),
                )
        segment_count, tail = divmod(session_span, segment_span)
        if tail:
            segment_count += 1
        balance = session.get("balance_live_segments", False)

        segments = []
        segment_start = start_at
        segment_index = 1

        while segment_start < end_at:
            if balance:
                # Spread the remainder without leaving a short last window.
                segment_end = start_at + session_span * segment_index / segment_count
            else:
                segment_end = min(segment_start + segment_span, end_at)

            overlapping_tasks = [
                task
                for task, rise_at, set_at in parsed_tasks
                if rise_at < segment_end
                and set_at > segment_start
            ]

            segment_transmitters = []

            for task in overlapping_tasks:
                for transmitter in task.get("transmitters", []):
                    segment_transmitters.append({
                        "norad_id": task.get("norad_id"),
                        "satellite_name": task.get("satellite_name"),
                        **transmitter,
                    })

            segment = {
                "segment_index": segment_index,
                "start_at": segment_start.isoformat(),
                "end_at": segment_end.isoformat(),
                "duration_seconds": (
                    segment_end - segment_start
                ).total_seconds(),
                "center_frequency_hz": (
                    session["center_frequency_hz"]
                ),
                "low_hz": session["low_hz"],
                "high_hz": session["high_hz"],
                "bandwidth_hz": session["bandwidth_hz"],
                "tasks": overlapping_tasks,
                "transmitters": segment_transmitters,
            }

            segments.append(segment)

            segment_start = segment_end
            segment_index += 1

        return {
            "session_start_at": start_at.isoformat(),
            "session_end_at": end_at.isoformat(),
            "segment_duration_seconds": (
                segment_span.total_seconds()
            ),
            "segment_count": len(segments),
            "segments": segments,
        }
