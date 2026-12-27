import logging
import os
from datetime import datetime, timezone, timedelta

from app.database import (
    get_active_capture_task_keys,
    get_listening_tasks_in_window,
)
from app.decoder_context import build_decoder_contexts
from app.rf_window_selector import RFWindowSelector
from app.science_priority import is_vhf_trial_channel, science_priority
from app.pass_window import live_window
from app.signal_identity import build_signal_key
from app.satellite_identity import has_identity_conflict


logger = logging.getLogger(__name__)

METEOR_IDS = (57166, 59051)
METEOR_CAPTURE_CENTER_HZ = 137_650_000
METEOR_DUAL_CHANNEL_CENTER_HZ = 137_506_250
METEOR_LRPT_MARGIN_HZ = 100_000
VHF_PRIORITY_LOW_HZ = 130_000_000
VHF_PRIORITY_HIGH_HZ = 150_000_000


def priority_rank(task):
    frequency = float(
        task.get("center_frequency_hz")
        or task.get("frequency_hz")
        or 0
    )

    if (
        task.get("norad_id") in METEOR_IDS
        and 137_000_000 <= frequency <= 138_000_000
    ):
        return 2

    if VHF_PRIORITY_LOW_HZ <= frequency <= VHF_PRIORITY_HIGH_HZ:
        return 1

    return 0


def is_priority(task):
    return priority_rank(task) > 0



class RuntimePlanner:
    def __init__(
        self,
        bandwidth_hz=1_024_000,
        lookahead_seconds=600,
        task_limit=500,
        frequency_tracker=None,
        guard_hz=0,
        estimate_doppler_bounds=False,
        decoder_registry=None,
        live_backlog=None,
        uhf_until=None,
        visibility=None,
        science_first=False,
    ):
        self.bandwidth_hz = int(bandwidth_hz)
        self.lookahead_seconds = int(lookahead_seconds)
        self.task_limit = int(task_limit)
        self.frequency_tracker = frequency_tracker
        self.estimate_doppler_bounds = estimate_doppler_bounds
        self.decoder_registry = decoder_registry
        self.live_backlog = live_backlog
        self.uhf_until = uhf_until
        self.visibility = visibility
        self.science_first = science_first

        # Override when the spacecraft operator changes its active downlink.
        self.lrpt = {entry.strip() for entry in os.environ.get(
            "GS_LRPT_CHANNELS", "59051:137900000,57166:137900000").split(",")}
        self.lrpt.discard("59051:137912500")
        self.lrpt.discard("57166:137912500")
        self.selector = RFWindowSelector(
            bandwidth_hz=self.bandwidth_hz,
            lookahead_seconds=self.lookahead_seconds,
            guard_hz=guard_hz,
            priority_function=(
                self.reception_priority
                if self.science_first else None
            ),
        )

    def reception_priority(self, task):
        if self.science_first:
            return science_priority(task)
        return priority_rank(task)

    def reservation_required(self, task):
        if self.science_first:
            return self.reception_priority(task) >= 60
        return is_priority(task)

    def _has_compatible_decoder(self, task):
        if (task["norad_id"] in (57166, 59051)
                and f"{task['norad_id']}:{int(task.get('center_frequency_hz') or task.get('frequency_hz') or 0)}" not in self.lrpt):
            return False
        transmitters = [{
            "norad_id": task["norad_id"],
            "satellite_name": task["satellite_name"],
            **transmitter,
        } for transmitter in task.get("transmitters", [])]

        for context in build_decoder_contexts({"transmitters": transmitters}):
            if context["protocol"] == "AUDIO" and self.decoder_registry.get("audio") is None:
                continue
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
                frequency_hz=context["frequency_hz"],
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

        if self.live_backlog is not None and self.estimate_doppler_bounds:
            tracker = getattr(self.frequency_tracker, "satellite_tracker", None)
            if getattr(tracker, "satellites", None) == {}:
                # The catalog loads on the maintenance thread. Keep existing
                # sessions runnable but do not reserve uncorrected windows.
                return {"status": "awaiting_catalog", "candidate_count": 0, "session": None}

        horizon = now.timestamp() + (max(1230, self.lookahead_seconds)
                                     if self.live_backlog is not None else self.lookahead_seconds)

        end_at = datetime.fromtimestamp(
            horizon,
            tz=timezone.utc,
        )

        tasks = get_listening_tasks_in_window(
            now,
            end_at,
            limit=self.task_limit,
        )

        # Reject stale tasks with conflicting identities
        # before live selection or RF fallback.
        tasks = [
            task for task in tasks
            if not has_identity_conflict(
                task.get("norad_id"),
                task.get("satellite_name"),
                task.get("low_hz"),
                task.get("high_hz"),
            )
        ]

        if self.live_backlog is not None:
            tasks = [live_window(t) for t in tasks]

        elif self.uhf_until and now < self.uhf_until:
            tasks = [
                task for task in tasks
                if 430_000_000 <= task["center_frequency_hz"] <= 440_000_000
            ]

        candidate_count = len(tasks)

        active_task_keys = get_active_capture_task_keys(now=now)

        tasks = [
            task
            for task in tasks
            if task["task_key"] not in active_task_keys
        ]

        available_candidate_count = len(tasks)

        if self.live_backlog is not None:
            tasks = [t for t in tasks if self.selector._parse_time(t["rise_at"]) <= end_at]
        if self.visibility is not None and self.live_backlog is not None:
            from app.visibility import visible_tasks
            tasks = list(visible_tasks(
                tasks, self.frequency_tracker.satellite_tracker,
                now, self.selector._parse_time, self.visibility
            ))

        if self.estimate_doppler_bounds and self.frequency_tracker is not None:
            tasks = self.frequency_tracker.estimate_task_rf_bounds(tasks, at_time=now)

        reserve = None
        priority_reservations = []
        selection = None
        compatible_count = None
        policy = "rf_score"
        if self.decoder_registry is not None:
            compatible = [task for task in tasks if self._has_compatible_decoder(task)]
            compatible_count = len(compatible)
            compatible_keys = {task["task_key"] for task in compatible}
            trial = (
                [task for task in tasks if task["task_key"] not in compatible_keys
                 and is_vhf_trial_channel(task)]
                if self.science_first else []
            )
            selectable = compatible + trial
            if self.live_backlog is not None:
                # Prefer passes already visible. Only reserve a future slot
                # when no current window fits. Never gate either band on IQ count.
                parse = self.selector._parse_time
                selectable = [t for t in selectable if
                    0 < (parse(t["set_at"]) - max(now, parse(t["rise_at"]))).total_seconds() <= 1200]
                compatible_count = sum(t["task_key"] in compatible_keys for t in selectable)
                priority_reservations = [
                    (parse(t["rise_at"]) - timedelta(seconds=60 if priority_rank(t) == 2 else 20), self.reception_priority(t))
                    for t in selectable
                    if self.reservation_required(t) and parse(t["rise_at"]) > now
                ]
                if priority_reservations:
                    reserve = min(start for start, rank in priority_reservations)
                    imminent_rank = max(
                        (rank for start, rank in priority_reservations if start <= now),
                        default=0,
                    )
                    if imminent_rank:
                        selectable = [
                            t for t in selectable
                            if self.reception_priority(t) >= imminent_rank
                        ]
                active = [t for t in selectable if parse(t["rise_at"]) <= now]
                orbital = [t for t in active if any(
                    ctx["protocol"] == "ORBCOMM" for ctx in build_decoder_contexts({
                        "transmitters": [dict(tx, norad_id=t["norad_id"], satellite_name=t["satellite_name"])
                                         for tx in t.get("transmitters", [])]
                    })
                )]
                meteor = [t for t in active if priority_rank(t) == 2]
                primary = [
                    t for t in meteor
                    if t["center_frequency_hz"] == 137900000
                ]
                # Give recordings with a data decoder priority over voice-only tasks.
                digital = [t for t in active if any(
                    ctx["protocol"] != "AUDIO" for ctx in build_decoder_contexts({
                        "transmitters": [dict(tx, norad_id=t["norad_id"], satellite_name=t["satellite_name"])
                                         for tx in t.get("transmitters", [])]
                    })
                )]
                vhf = [t for t in active if priority_rank(t) == 1]
                vhf_orbital = [t for t in orbital if priority_rank(t) == 1]
                vhf_digital = [t for t in digital if priority_rank(t) == 1]

                groups = (
                    (primary, meteor, active)
                    if self.science_first
                    else (
                        primary,
                        meteor,
                        vhf_orbital,
                        vhf_digital,
                        vhf,
                        orbital,
                        digital,
                        active,
                    )
                )

                for group in groups:
                    if group:
                        selection = self.selector.select(group, now=now)
                        if selection is not None:
                            break
                if selection is None:
                    future = sorted((t for t in selectable if parse(t["rise_at"]) > now),
                                    key=lambda t: parse(t["rise_at"]))
                    # A waiting reservation must not straddle the weather guard.
                    if reserve:
                        future = [
                            t for t in future
                            if not any(
                                rank > self.reception_priority(t)
                                and start <= parse(t["rise_at"])
                                for start, rank in priority_reservations
                            )
                        ]

                    for task in future:
                        # Keep the earliest feasible reservation as anchor.
                        selection = self.selector.select([task], now=now)
                        if selection is None:
                            continue
                        weather_anchor = (
                            priority_rank(task) == 2
                            if self.science_first
                            else is_priority(task)
                        )
                        if not weather_anchor:
                            group = [t for t in future
                                     if (
                                          priority_rank(t) != 2
                                          if self.science_first
                                          else not is_priority(t)
                                      )
                                     and parse(t["rise_at"]) < parse(task["set_at"])
                                     and parse(t["set_at"]) > parse(task["rise_at"])]
                            # Only accept a wider selection that retains the anchor.
                            combined = self.selector.select(group, now=now)
                            if combined and any(t["task_key"] == task["task_key"]
                                                for t in combined["tasks"]):
                                selection = combined
                        break
            elif selectable:
                selection = self.selector.select(selectable, now=now)
            policy = (
                "decoder_preferred" if selection is not None and any(
                    t["task_key"] in compatible_keys for t in selection["tasks"]
                ) else "vhf_trial" if selection is not None else "rf_fallback"
            )
        if selection is None and self.live_backlog is None:
            selection = self.selector.select(tasks, now=now)
        elif selection is None:
            policy = "live_no_eligible_target"

        decoder_summary = {}
        if compatible_count is not None:
            selected_count = sum(
                t["task_key"] in compatible_keys for t in selection["tasks"]
            ) if selection is not None and policy == "decoder_preferred" else 0
            decoder_summary = {
                "selection_policy": policy,
                "decoder_compatible_candidate_count": compatible_count,
                "decoder_compatible_selected_count": selected_count,
            }
            if selection is not None:
                logger.info(
                    "RF window strategy=%s compatible_candidates=%d compatible_selected=%d center_hz=%.0f",
                    "compatible decoder" if policy == "decoder_preferred" else
                    "VHF catalog trial without decoder" if policy == "vhf_trial" else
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

        weather = all(priority_rank(t) == 2 for t in selection["tasks"])

        # Prefer the offset center, keeping the full selected LRPT channel in band.
        if weather and self.live_backlog is not None and self.bandwidth_hz in (1_024_000, 2_000_000):
            half_bandwidth = self.bandwidth_hz / 2
            margin = max(METEOR_LRPT_MARGIN_HZ, self.selector.guard_hz)
            for center in (METEOR_CAPTURE_CENTER_HZ, METEOR_DUAL_CHANNEL_CENTER_HZ):
                low = center - half_bandwidth
                high = center + half_bandwidth
                if all(
                    low + margin <= task["low_hz"]
                    and task["high_hz"] <= high - margin
                    and low + self.selector.guard_hz <= task.get("rf_low_hz", task["low_hz"])
                    and task.get("rf_high_hz", task["high_hz"]) <= high - self.selector.guard_hz
                    for task in selection["tasks"]
                ):
                    selection.update(center_frequency_hz=center, low_hz=low, high_hz=high)
                    break
        selected_rank = max(
            self.reception_priority(t)
            for t in selection["tasks"]
        )
        higher_reservations = [
            start for start, rank in priority_reservations
            if rank > selected_rank
        ]
        if higher_reservations:
            common_end = min(common_end, min(higher_reservations))
        if common_end <= now or common_end <= common_start:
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
                "continuous_lrpt": weather and self.live_backlog is not None,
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
                        "rise_at": task.get("original_rise", task["rise_at"]),
                        "visible_start": task["rise_at"],
                        "visible_end": task["set_at"],
                        "set_at": task.get("original_set", task["set_at"]),
                        "modes": task["modes"],
                    }
                    for task in selected_tasks
                ],
            },
            "available_candidate_count": available_candidate_count,
            **decoder_summary,
        }
