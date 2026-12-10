import logging
from datetime import datetime, timezone

from app.database import (
    get_active_capture_task_keys,
    get_listening_tasks_in_window,
)
from app.decoder_context import build_decoder_contexts
from app.rf_window_selector import RFWindowSelector
from app.signal_identity import build_signal_key


logger = logging.getLogger(__name__)


class RuntimePlanner:
    def __init__(
        self,
        bandwidth_hz=2_000_000,
        lookahead_seconds=600,
        task_limit=500,
        frequency_tracker=None,
        guard_hz=0,
        estimate_doppler_bounds=False,
        decoder_registry=None,
    ):
        self.bandwidth_hz = int(bandwidth_hz)
        self.lookahead_seconds = int(lookahead_seconds)
        self.task_limit = int(task_limit)
        self.frequency_tracker = frequency_tracker
        self.estimate_doppler_bounds = estimate_doppler_bounds
        self.decoder_registry = decoder_registry

        self.selector = RFWindowSelector(
            bandwidth_hz=self.bandwidth_hz,
            lookahead_seconds=self.lookahead_seconds,
            guard_hz=guard_hz,
        )

    def _has_compatible_decoder(self, task):
        transmitters = [{
            "norad_id": task["norad_id"],
            "satellite_name": task["satellite_name"],
            **transmitter,
        } for transmitter in task.get("transmitters", [])]

        for context in build_decoder_contexts({"transmitters": transmitters}):
            try:
                build_signal_key(
                    context, data_formats=context["data_formats"],
                    symbol_rate=context["symbol_rate"],
                )
            except (TypeError, ValueError, OverflowError):
                continue
            if self.decoder_registry.find_compatible(
                protocols=[context["protocol"]],
                modulations=[context["modulation"]],
                data_formats=context["data_formats"],
                symbol_rate=context["symbol_rate"],
                norad_id=context["norad_id"],
                available_only=True,
            ):
                return True
        return False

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

        selection = None
        compatible_count = None
        policy = "rf_score"
        if self.decoder_registry is not None:
            compatible = [task for task in tasks if self._has_compatible_decoder(task)]
            compatible_count = len(compatible)
            if compatible:
                selection = self.selector.select(compatible, now=now)
            policy = "decoder_preferred" if selection is not None else "rf_fallback"
        if selection is None:
            selection = self.selector.select(tasks, now=now)

        decoder_summary = {}
        if compatible_count is not None:
            selected_count = selection["task_count"] if policy == "decoder_preferred" else 0
            decoder_summary = {
                "selection_policy": policy,
                "decoder_compatible_candidate_count": compatible_count,
                "decoder_compatible_selected_count": selected_count,
            }
            if selection is not None:
                logger.info(
                    "RF window strategy=%s compatible_candidates=%d compatible_selected=%d center_hz=%.0f",
                    "compatible decoder" if policy == "decoder_preferred" else
                    "no compatible candidates" if not compatible_count else "compatible candidates outside fit",
                    compatible_count, selected_count, selection["center_frequency_hz"],
                )

        if selection is None:
            return {
                "status": "no_candidate",
                "generated_at": now.isoformat(),
                "lookahead_seconds": self.lookahead_seconds,
                "candidate_count": candidate_count,
                "session": None,
                "available_candidate_count": available_candidate_count,
                **decoder_summary,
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
                **decoder_summary,
            }

        capture_start = max(common_start, now)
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
                "start_at": capture_start.isoformat(),
                "window_start_at": common_start.isoformat(),
                "end_at": common_end.isoformat(),
                "duration_seconds": (
                    common_end - capture_start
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
            **decoder_summary,
        }
