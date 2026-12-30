from datetime import datetime, timezone
from math import isfinite


DEFAULT_BANDWIDTH_HZ = 2_000_000


class RFWindowSelector:

    def __init__(
        self,
        bandwidth_hz=DEFAULT_BANDWIDTH_HZ,
        lookahead_seconds=60,
        guard_hz=0,
        priority_function=None,
    ):
        self.bandwidth_hz = int(bandwidth_hz)
        self.lookahead_seconds = int(lookahead_seconds)
        self.guard_hz = float(guard_hz)
        self.priority_function = priority_function

        if self.bandwidth_hz <= 0:
            raise ValueError("Bandwidth must be positive")

        if not isfinite(self.guard_hz) or not 0 <= self.guard_hz < self.bandwidth_hz / 2:
            raise ValueError("RF guard per side must be nonnegative and below half the bandwidth")

        if self.lookahead_seconds < 0:
            raise ValueError("Lookahead cannot be negative")

    @staticmethod
    def _parse_time(value):
        result = datetime.fromisoformat(value)

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result

    def select(self, tasks, now=None):
        if now is None:
            now = datetime.now(timezone.utc)

        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        horizon = now.timestamp() + self.lookahead_seconds
        candidates = []

        for task in tasks:
            rise = self._parse_time(task["rise_at"])
            set_time = self._parse_time(task["set_at"])

            if set_time <= now:
                continue

            if rise.timestamp() > horizon:
                continue

            low = float(task.get("rf_low_hz", task["low_hz"]))
            high = float(task.get("rf_high_hz", task["high_hz"]))

            if not (isfinite(low) and isfinite(high)) or high < low:
                continue

            low -= self.guard_hz
            high += self.guard_hz
            if high - low > self.bandwidth_hz:
                continue

            candidates.append({
                **task,
                "_low": low,
                "_high": high,
                "_rise": rise,
                "_set": set_time,
                "_score": self._task_score(task, rise, set_time, now),
                "_priority": (
                    self.priority_function(task)
                    if self.priority_function is not None
                    else 0
                ),
            })

        if not candidates:
            return None

        candidates.sort(
            key=lambda item: (
                item["_low"],
                item["_high"],
                item["_rise"],
            )
        )

        best = None
        best_rank = None

        half_bandwidth = self.bandwidth_hz / 2
        # A task fits for left edges in [high - bandwidth, low].
        # Between adjacent endpoints the set of fitting tasks is constant.
        endpoints = sorted(
            {task["_high"] - self.bandwidth_hz for task in candidates}
            | {task["_low"] for task in candidates}
        )
        # A single carrier remains centered; equally ranked shared windows
        # prefer the largest distance from the receiver band edges.
        centered_edges = [
            (task["_low"] + task["_high"]) / 2 - half_bandwidth
            for task in candidates
        ]
        interior_edges = [
            (left + right) / 2 for left, right in zip(endpoints, endpoints[1:])
        ]

        for window_low in dict.fromkeys(centered_edges + interior_edges + endpoints):
            window_high = window_low + self.bandwidth_hz

            selected = [
                task
                for task in candidates
                if task["_low"] >= window_low
                and task["_high"] <= window_high
            ]

            if not selected:
                continue

            # Tasks may be sequential. They do not need
            # to share a common time intersection.
            session_start = min(
                task["_rise"] for task in selected
            )

            session_end = max(
                task["_set"] for task in selected
            )

            if session_end <= session_start:
                continue

            score = round(sum(task["_score"] for task in selected), 3)

            rank = (
                max(task["_priority"] for task in selected),
                score,
                min(
                    min(task["_low"] - window_low, window_high - task["_high"])
                    for task in selected
                ),
            )

            if best_rank is None or rank > best_rank:
                best_rank = rank
                best = {
                    "low_hz": window_low,
                    "high_hz": window_high,
                    "center_frequency_hz": (
                        window_low + half_bandwidth
                    ),
                    "bandwidth_hz": self.bandwidth_hz,
                    "task_count": len(selected),
                    "satellite_count": len({
                        task["norad_id"]
                        for task in selected
                    }),
                    "score": score,
                    "common_start": session_start.isoformat(),
                    "common_end": session_end.isoformat(),
                    "common_duration_seconds": (
                        session_end - session_start
                    ).total_seconds(),
                    "tasks": [
                        {
                            key: value
                            for key, value in task.items()
                            if not key.startswith("_")
                        }
                        for task in selected
                    ],
                }

        return best

    @staticmethod
    def _task_score(task, rise, set_time, now):
        if rise <= now < set_time:
            time_score = 100
        else:
            time_score = max(0, 60 - max(0, (rise - now).total_seconds()))
        return time_score + float(task.get("max_elevation_deg") or 0) * 0.1

    @classmethod
    def _score(cls, tasks, now):
        return round(sum(
            cls._task_score(task, cls._parse_time(task["rise_at"]), cls._parse_time(task["set_at"]), now)
            for task in tasks
        ), 3)
