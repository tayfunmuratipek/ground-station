from datetime import datetime, timezone

from app.database import (
    get_active_capture_task_keys,
    get_listening_tasks_in_window,
)
from app.rf_window_selector import RFWindowSelector


class RuntimePlanner:
    def __init__(
        self,
        bandwidth_hz=2_000_000,
        lookahead_seconds=600,
        task_limit=500,
        frequency_tracker=None,
        guard_hz=0,
        estimate_doppler_bounds=False,
    ):
        self.bandwidth_hz = int(bandwidth_hz)
        self.lookahead_seconds = int(lookahead_seconds)
        self.task_limit = int(task_limit)
        self.frequency_tracker = frequency_tracker
        self.estimate_doppler_bounds = estimate_doppler_bounds

        self.selector = RFWindowSelector(
            bandwidth_hz=self.bandwidth_hz,
            lookahead_seconds=self.lookahead_seconds,
            guard_hz=guard_hz,
        )

    def build_plan(self, now=None):
        if now is None:
            now = datetime.now(timezone.utc)

        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        now = now.astimezone(timezone.utc)

        horizon = now.timestamp() + self.lookahead_seconds

        end_at = datetime.fromtimestamp(
            horizon,
            tz=timezone.utc,
        )

        tasks = get_listening_tasks_in_window(
            now,
            end_at,
            limit=self.task_limit,
        )

        candidate_count = len(tasks)

        active_task_keys = get_active_capture_task_keys(now=now)

        tasks = [
            task
            for task in tasks
            if task["task_key"] not in active_task_keys
        ]

        available_candidate_count = len(tasks)

        if self.estimate_doppler_bounds and self.frequency_tracker is not None:
            tasks = self.frequency_tracker.estimate_task_rf_bounds(tasks, at_time=now)

        selection = self.selector.select(
            tasks,
            now=now,
        )

        if selection is None:
            return {
                "status": "no_candidate",
                "generated_at": now.isoformat(),
                "lookahead_seconds": self.lookahead_seconds,
                "candidate_count": candidate_count,
                "session": None,
                "available_candidate_count": available_candidate_count,
            }

        common_start = datetime.fromisoformat(
            selection["common_start"]
        )

        common_end = datetime.fromisoformat(
            selection["common_end"]
        )

        if common_start.tzinfo is None:
            common_start = common_start.replace(
                tzinfo=timezone.utc
            )

        if common_end.tzinfo is None:
            common_end = common_end.replace(
                tzinfo=timezone.utc
            )

        if common_end <= now:
            return {
                "status": "no_candidate",
                "generated_at": now.isoformat(),
                "lookahead_seconds": self.lookahead_seconds,
                "candidate_count": candidate_count,
                "session": None,
                "available_candidate_count": available_candidate_count,
            }

        selected_tasks = selection["tasks"]

        if self.frequency_tracker is not None:
            selected_tasks = self.frequency_tracker.track_tasks(
                selected_tasks,
                at_time=now,
            )

        return {
            "status": "planned",
            "generated_at": now.isoformat(),
            "lookahead_seconds": self.lookahead_seconds,
            "candidate_count": candidate_count,
            "session": {
                "require_pending_tasks": True,
                "start_at": common_start.isoformat(),
                "end_at": common_end.isoformat(),
                "duration_seconds": (
                    common_end - common_start
                ).total_seconds(),
                "center_frequency_hz": (
                    selection["center_frequency_hz"]
                ),
                "low_hz": selection["low_hz"],
                "high_hz": selection["high_hz"],
                "bandwidth_hz": selection["bandwidth_hz"],
                "task_count": selection["task_count"],
                "satellite_count": selection["satellite_count"],
                "score": selection["score"],
                "tasks": [
                    {
                        "task_key": task["task_key"],
                        "satellite_name": task["satellite_name"],
                        "norad_id": task["norad_id"],
                        "frequency_hz": task["center_frequency_hz"],
                        "nominal_frequency_hz": task["center_frequency_hz"],
                        "tuning_frequency_hz": task["center_frequency_hz"],
                        "low_hz": task["low_hz"],
                        "high_hz": task["high_hz"],
                        "transmitters": [
                            {
                                **transmitter,
                                **(
                                    {
                                        "tuning_frequency_hz": (
                                            transmitter["correction_frequency_hz"]
                                            if transmitter.get("tracking_status") == "tracked"
                                            else transmitter["nominal_frequency_hz"]
                                        )
                                    }
                                    if (
                                        transmitter.get("correction_frequency_hz") is not None
                                        if transmitter.get("tracking_status") == "tracked"
                                        else transmitter.get("nominal_frequency_hz") is not None
                                    )
                                    else {}
                                ),
                            }
                            for transmitter in task.get("transmitters", [])
                        ],
                        "rise_at": task["rise_at"],
                        "set_at": task["set_at"],
                        "modes": task["modes"],
                    }
                    for task in selected_tasks
                ],
            },
            "available_candidate_count": available_candidate_count,
        }
