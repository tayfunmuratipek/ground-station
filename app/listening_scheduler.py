
import json
import sqlite3

from datetime import datetime, timezone
from pathlib import Path
from app.mode_normalizer import normalize_modes
from app.science_priority import EQSL_IDS
from app.science_priority import EQSL_IDS
from app.satellite_identity import has_identity_conflict
from app.database import (
    save_listening_tasks,
    skip_expired_listening_tasks,
)

DATABASE_PATH = Path(
    "/var/lib/ground-station/database/groundstation.db"
)

OUTPUT_PATH = Path(
    "/var/lib/ground-station/archive/listening_schedule.json"
)

MIN_FREQUENCY_HZ = 500_000
MAX_FREQUENCY_HZ = 1_766_000_000

# Planning assumption only. Not hardware-verified.
DEFAULT_WINDOW_BANDWIDTH_HZ = 2_000_000


class ListeningScheduler:

    def __init__(
        self,
        database_path=DATABASE_PATH,
        output_path=OUTPUT_PATH,
        window_bandwidth_hz=DEFAULT_WINDOW_BANDWIDTH_HZ,
    ):
        self.database_path = Path(database_path)
        self.output_path = Path(output_path)
        self.window_bandwidth_hz = int(window_bandwidth_hz)

        if self.window_bandwidth_hz <= 0:
            raise ValueError(
                "Window bandwidth must be greater than zero"
            )

    @staticmethod
    def _normalize_datetime(value):
        result = datetime.fromisoformat(value)

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result

    def _load_tasks(self, now):

        connection = sqlite3.connect(
            self.database_path,
            timeout=30,
        )

        connection.row_factory = sqlite3.Row

        query = f"""
        SELECT
            p.norad_id,
            p.satellite_name,
            p.rise_at,
            p.set_at,
            p.max_elevation_deg,
            r.low_hz,
            r.high_hz,
            r.mode,
            r.source,
            r.description,
            r.modulation,
            r.baudrate,
            r.framing,
            r.transmitter_name,
            r.frequency_type,
            r.status
        FROM satellite_passes p
        JOIN radio_frequencies r
            ON p.norad_id = r.norad_id
        WHERE p.set_at >= ?
          AND (
              r.status IN ('active', 'definition')
              OR (
                  r.status = 'unknown'
                  AND p.norad_id IN ({",".join(map(str, sorted(EQSL_IDS)))})
                  AND LOWER(TRIM(r.frequency_type)) = 'exact'
                  AND r.low_hz = r.high_hz
              )
          )
          AND LOWER(TRIM(r.frequency_type)) != 'incomplete'
          AND r.high_hz >= ?
          AND r.low_hz <= ?
        ORDER BY p.rise_at
        """

        try:
            rows = connection.execute(
                query,
                (
                   now.isoformat(),
                   MIN_FREQUENCY_HZ,
                   MAX_FREQUENCY_HZ,
                ),
            ).fetchall()
        finally:
            connection.close()

        opportunities = {}
        opportunities_by_norad = {}

        for row in rows:
            if has_identity_conflict(
                row["norad_id"],
                row["satellite_name"],
                row["low_hz"],
                row["high_hz"],
            ):
                continue

            rise_at = self._normalize_datetime(
                row["rise_at"]
            )

            set_at = self._normalize_datetime(
                row["set_at"]
            )

            if set_at <= now:
                continue

            effective_low_hz = max(
                int(row["low_hz"]),
                MIN_FREQUENCY_HZ,
            )
            effective_high_hz = min(
                int(row["high_hz"]),
                MAX_FREQUENCY_HZ,
            )

            if effective_low_hz > effective_high_hz:
                continue

            pass_key = None

            for candidate_key in opportunities_by_norad.get(
                row["norad_id"], []
            ):
                candidate = opportunities[candidate_key]
                if candidate["norad_id"] != row["norad_id"]:
                    continue

                candidate_rise = self._normalize_datetime(
                    candidate["rise_at"]
                )
                candidate_set = self._normalize_datetime(
                    candidate["set_at"]
                )

                overlap_start = max(rise_at, candidate_rise)
                overlap_end = min(set_at, candidate_set)

                overlap_seconds = (
                    overlap_end - overlap_start
                ).total_seconds()

                shorter_duration = min(
                    (set_at - rise_at).total_seconds(),
                    (candidate_set - candidate_rise).total_seconds(),
                )

                if (
                    shorter_duration > 0
                    and overlap_seconds / shorter_duration >= 0.5
                ):
                    pass_key = candidate_key
                    break

            if pass_key is None:
                pass_key = (
                    row["norad_id"],
                    rise_at.isoformat(),
                    set_at.isoformat(),
                )

            frequency_key = (
                effective_low_hz,
                effective_high_hz,
            )

            if pass_key not in opportunities:
                opportunities[pass_key] = {
                    "norad_id": row["norad_id"],
                    "satellite_name": row["satellite_name"],
                    "rise_at": rise_at.isoformat(),
                    "set_at": set_at.isoformat(),
                    "max_elevation_deg": float(
                        row["max_elevation_deg"]
                    ),
                    "frequencies": {},
                }

                opportunities_by_norad.setdefault(
                    row["norad_id"], []
                ).append(pass_key)

            opportunity = opportunities[pass_key]

            existing_set = self._normalize_datetime(
                opportunity["set_at"]
            )

            if set_at > existing_set:
                opportunity["set_at"] = set_at.isoformat()

            opportunity["max_elevation_deg"] = max(
                opportunity["max_elevation_deg"],
                float(row["max_elevation_deg"]),
            )

            if frequency_key not in opportunity["frequencies"]:
                opportunity["frequencies"][frequency_key] = {
                    "low_hz": frequency_key[0],
                    "high_hz": frequency_key[1],
                    "modes": set(),
                    "sources": set(),
                    "transmitters": [],
                }

            frequency = opportunity["frequencies"][
                frequency_key
            ]

            if row["mode"]:
                frequency["modes"].add(row["mode"])

            if row["source"]:
                frequency["sources"].add(row["source"])
            transmitter = {
                "source": row["source"],
                "description": row["description"],
                "low_hz": row["low_hz"],
                "high_hz": row["high_hz"],
                "frequency_type": row["frequency_type"],
                "mode": row["mode"],
                "modulation": row["modulation"],
                "baudrate": row["baudrate"],
                "framing": row["framing"],
                "transmitter_name": row["transmitter_name"],
            }

            if any(
                value is not None
                for key, value in transmitter.items()
                if key not in ("source", "description")
            ):
                if transmitter not in frequency["transmitters"]:
                    frequency["transmitters"].append(transmitter)

        schedule = []

        for opportunity in opportunities.values():

            rise_at = self._normalize_datetime(
                opportunity["rise_at"]
            )

            set_at = self._normalize_datetime(
                opportunity["set_at"]
            )

            for frequency in opportunity["frequencies"].values():

                schedule.append({
                    "norad_id": opportunity["norad_id"],
                    "satellite_name": opportunity["satellite_name"],
                    "rise_at": opportunity["rise_at"],
                    "set_at": opportunity["set_at"],
                    "seconds_until_rise": max(
                        0,
                        int((rise_at - now).total_seconds()),
                    ),
                    "seconds_remaining": max(
                        0,
                        int((set_at - now).total_seconds()),
                    ),
                    "max_elevation_deg": opportunity[
                        "max_elevation_deg"
                    ],
                    "low_hz": frequency["low_hz"],
                    "high_hz": frequency["high_hz"],
                    "center_frequency_hz": (
                        frequency["low_hz"]
                        + frequency["high_hz"]
                    ) // 2,
                    "modes": sorted(frequency["modes"]),
                    "mode_classification": normalize_modes(
                        sorted(frequency["modes"])
                    ),
                    "sources": sorted(frequency["sources"]),
                    "transmitters": frequency["transmitters"],
                    "status": (
                        "upcoming"
                        if rise_at > now
                        else "ongoing"
                    ),
                })

        schedule.sort(
            key=lambda task: (
                task["rise_at"],
                -task["max_elevation_deg"],
                task["center_frequency_hz"],
            )
        )

        return schedule

    @staticmethod
    def _calculate_concurrency(tasks):

        events = []

        for index, task in enumerate(tasks):

            start = ListeningScheduler._normalize_datetime(
                task["rise_at"]
            )

            end = ListeningScheduler._normalize_datetime(
                task["set_at"]
            )

            events.append((start, 1, index))
            events.append((end, -1, index))

        events.sort(
            key=lambda event: (
                event[0],
                event[1],
            )
        )

        active = {}
        maximum_tasks = 0
        maximum_satellites = 0
        peak_time = None

        for timestamp, change, index in events:

            if change == -1:
                active.pop(index, None)
            else:
                active[index] = tasks[index]

            satellite_count = len({
                task["norad_id"]
                for task in active.values()
            })

            if len(active) > maximum_tasks:
                maximum_tasks = len(active)
                maximum_satellites = satellite_count
                peak_time = timestamp

        return {
            "maximum_simultaneous_tasks": maximum_tasks,
            "maximum_simultaneous_satellites": maximum_satellites,
            "peak_time": (
                peak_time.isoformat()
                if peak_time else None
            ),
        }

    def _build_rf_windows(self, tasks):

        frequency_ranges = sorted({
            (
                task["low_hz"],
                task["high_hz"],
            )
            for task in tasks
        })

        groups = []
        current_group = []

        for low_hz, high_hz in frequency_ranges:

            if not current_group:
                current_group = [(low_hz, high_hz)]
                continue

            group_low = min(
                item[0] for item in current_group
            )

            proposed_high = max(
                max(item[1] for item in current_group),
                high_hz,
            )

            if (
                proposed_high - group_low
                <= self.window_bandwidth_hz
            ):
                current_group.append(
                    (low_hz, high_hz)
                )
            else:
                groups.append(current_group)
                current_group = [(low_hz, high_hz)]

        if current_group:
            groups.append(current_group)

        windows = []

        for index, group in enumerate(groups, 1):

            window_low = min(
                item[0] for item in group
            )

            window_high = max(
                item[1] for item in group
            )

            group_frequencies = set(group)

            window_tasks = [
                task
                for task in tasks
                if (
                    task["low_hz"],
                    task["high_hz"],
                ) in group_frequencies
            ]

            window_tasks.sort(
                key=lambda task: (
                    task["rise_at"],
                    task["low_hz"],
                )
            )

            windows.append({
                "window_id": index,
                "low_hz": window_low,
                "high_hz": window_high,
                "center_frequency_hz": (
                    window_low + window_high
                ) // 2,
                "required_bandwidth_hz": (
                    window_high - window_low
                ),
                "frequency_ranges": len(group_frequencies),
                "task_count": len(window_tasks),
                "satellite_count": len({
                    task["norad_id"]
                    for task in window_tasks
                }),
                "tasks": [
                    {
                        "norad_id": task["norad_id"],
                        "satellite_name": task["satellite_name"],
                        "rise_at": task["rise_at"],
                        "set_at": task["set_at"],
                        "low_hz": task["low_hz"],
                        "high_hz": task["high_hz"],
                        "modes": task["modes"],
                        "mode_classification": task[
                            "mode_classification"
                        ],
                    }
                    for task in window_tasks
                ],
            })

        return windows

    def generate_schedule(self):

        now = datetime.now(timezone.utc)

        schedule = self._load_tasks(now)

        concurrency = self._calculate_concurrency(
            schedule
        )

        rf_windows = self._build_rf_windows(
            schedule
        )

        result = {
            "generated_at": now.isoformat(),
            "receiver": {
                "device": "RTL-SDR Blog V4L",
                "minimum_frequency_hz": MIN_FREQUENCY_HZ,
                "maximum_frequency_hz": MAX_FREQUENCY_HZ,
                "analysis_window_bandwidth_hz": (
                    self.window_bandwidth_hz
                ),
                "bandwidth_is_hardware_verified": False,
            },
            "statistics": {
                "total_tasks": len(schedule),
                "unique_satellites": len({
                    task["norad_id"]
                    for task in schedule
                }),
                "unique_frequencies": len({
                    (
                        task["low_hz"],
                        task["high_hz"],
                    )
                    for task in schedule
                }),
                "rf_windows": len(rf_windows),
                "maximum_simultaneous_tasks": (
                    concurrency["maximum_simultaneous_tasks"]
                ),
                "maximum_simultaneous_satellites": (
                    concurrency["maximum_simultaneous_satellites"]
                ),
                "peak_time": concurrency["peak_time"],
            },
            "tasks": schedule,
            "rf_windows": rf_windows,
        }

        self.output_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        temporary_path = self.output_path.with_suffix(
            ".tmp"
        )

        with temporary_path.open(
            "w",
            encoding="utf-8",
        ) as file:
            json.dump(
                result,
                file,
                indent=2,
                ensure_ascii=False,
            )

        self.last_database_sync = save_listening_tasks(
            schedule,
            database_path=self.database_path,
            reconcile_at=now,
        )

        temporary_path.replace(self.output_path)

        self.last_expired_tasks = skip_expired_listening_tasks(now, database_path=self.database_path)

        return result


if __name__ == "__main__":

    scheduler = ListeningScheduler()

    result = scheduler.generate_schedule()

    print("=== LISTENING SCHEDULER ===")

    print("Generated:", result["generated_at"])

    print(
        "Total listening tasks:",
        result["statistics"]["total_tasks"],
    )

    print(
        "Unique satellites:",
        result["statistics"]["unique_satellites"],
    )

    print(
        "Unique frequencies:",
        result["statistics"]["unique_frequencies"],
    )

    print(
        "RF windows:",
        result["statistics"]["rf_windows"],
    )

    print(
        "Maximum simultaneous tasks:",
        result["statistics"]["maximum_simultaneous_tasks"],
    )

    print(
        "Maximum simultaneous satellites:",
        result["statistics"]["maximum_simultaneous_satellites"],
    )

    print(
        "Peak time:",
        result["statistics"]["peak_time"],
    )

    print("Output:", OUTPUT_PATH)

    print("\n=== RF WINDOWS ===")

    for window in result["rf_windows"]:

        print(
            f'#{window["window_id"]}',
            f'{window["low_hz"] / 1_000_000:.6f}',
            "-",
            f'{window["high_hz"] / 1_000_000:.6f} MHz',
            "|",
            window["task_count"],
            "tasks",
            "|",
            window["satellite_count"],
            "satellites",
        )
