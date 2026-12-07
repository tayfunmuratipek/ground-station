"""
Per-transmitter Doppler frequency tracking.

Only transmitters with an explicitly known exact carrier frequency
are eligible for Doppler correction. Frequency ranges and incomplete
records are preserved without inferring a nominal carrier.
"""

from datetime import datetime, timezone
from math import isfinite

from app.decoder_context import build_decoder_contexts
from app.signal_profiles import (
    NUSAT_1_CHANNEL_BANDWIDTH_HZ,
    NUSAT_1_DOWNLINK_HZ,
    NUSAT_1_NORAD_ID,
    channel_profile,
    NUSAT_1_RF_TRANSITION_HZ,
)


class FrequencyTracker:
    def __init__(self, satellite_tracker):
        if satellite_tracker is None:
            raise ValueError("satellite_tracker is required.")

        self.satellite_tracker = satellite_tracker

    @staticmethod
    def _normalize_time(at_time):
        if at_time is None:
            return datetime.now(timezone.utc)

        if at_time.tzinfo is None:
            return at_time.replace(tzinfo=timezone.utc)

        return at_time.astimezone(timezone.utc)

    def track_transmitters(
        self,
        norad_id,
        transmitters,
        at_time=None,
        calculation_cache=None,
    ):
        """
        Apply Doppler tracking to eligible transmitters.

        Returns new dictionaries without modifying the input records.
        """
        results = []
        at_time = self._normalize_time(at_time)

        if calculation_cache is None:
            calculation_cache = {}

        for transmitter in transmitters or []:
            tracked = dict(transmitter)

            frequency_type = (
                tracked.get("frequency_type") or "range"
            ).lower()

            if frequency_type != "exact":
                tracked.update({
                    "nominal_frequency_hz": None,
                    "doppler_shift_hz": None,
                    "observed_frequency_hz": None,
                    "correction_frequency_hz": None,
                    "radial_velocity_m_s": None,
                    "doppler_timestamp": None,
                    "tracking_status": "not_trackable",
                    "tracking_reason": (
                        "Frequency record is not an exact carrier."
                    ),
                })
                results.append(tracked)
                continue

            try:
                nominal_frequency_hz = float(
                    tracked["low_hz"]
                )

                if nominal_frequency_hz <= 0:
                    raise ValueError(
                        "Nominal frequency must be positive."
                    )

                cache_key = (
                    int(norad_id),
                    nominal_frequency_hz,
                    at_time.isoformat(),
                )

                if cache_key not in calculation_cache:
                    calculation_cache[cache_key] = (
                        self.satellite_tracker.get_doppler(
                            norad_id=norad_id,
                            transmit_frequency_hz=(
                                nominal_frequency_hz
                            ),
                            at_time=at_time,
                        )
                    )

                doppler_result = calculation_cache[cache_key]

                tracked.update({
                    "nominal_frequency_hz": (
                        nominal_frequency_hz
                    ),
                    "doppler_shift_hz": (
                        doppler_result["doppler_shift_hz"]
                    ),
                    "observed_frequency_hz": (
                        doppler_result["observed_frequency_hz"]
                    ),
                    "correction_frequency_hz": (
                        doppler_result["correction_frequency_hz"]
                    ),
                    "radial_velocity_m_s": (
                        doppler_result["radial_velocity_m_s"]
                    ),
                    "doppler_timestamp": (
                        doppler_result["timestamp"]
                    ),
                    "tracking_status": "tracked",
                    "tracking_reason": None,
                })

            except (KeyError, TypeError, ValueError, RuntimeError) as error:
                tracked.update({
                    "nominal_frequency_hz": tracked.get("low_hz"),
                    "doppler_shift_hz": None,
                    "observed_frequency_hz": None,
                    "correction_frequency_hz": None,
                    "radial_velocity_m_s": None,
                    "doppler_timestamp": None,
                    "tracking_status": "error",
                    "tracking_reason": str(error),
                })

            except Exception as error:
                tracked.update({
                    "nominal_frequency_hz": tracked.get("low_hz"),
                    "doppler_shift_hz": None,
                    "observed_frequency_hz": None,
                    "correction_frequency_hz": None,
                    "radial_velocity_m_s": None,
                    "doppler_timestamp": None,
                    "tracking_status": "error",
                    "tracking_reason": (
                        f"Unexpected Doppler error: {error}"
                    ),
                })

            results.append(tracked)

        return results

    @staticmethod
    def _required_half_bandwidth(task, transmitter, frequency_hz):
        try:
            bandwidth = float(transmitter.get("occupied_bandwidth_hz") or 0)
        except (OverflowError, TypeError, ValueError):
            bandwidth = 0
        if not isfinite(bandwidth) or bandwidth < 0:
            bandwidth = 0
        if int(task["norad_id"]) == NUSAT_1_NORAD_ID and frequency_hz == NUSAT_1_DOWNLINK_HZ:
            # Leave transition space beyond the decoder passband at either RF edge.
            bandwidth = max(
                bandwidth, NUSAT_1_CHANNEL_BANDWIDTH_HZ + 2 * NUSAT_1_RF_TRANSITION_HZ,
            )
        else:
            contexts = build_decoder_contexts({"transmitters": [{
                **transmitter, "norad_id": task["norad_id"],
                "satellite_name": task.get("satellite_name"),
            }]})
            for context in contexts:
                profile = channel_profile(context)
                if profile is not None:
                    passband, _, transition = profile
                    bandwidth = max(bandwidth, passband + 2 * transition)
        return bandwidth / 2

    def estimate_task_rf_bounds(self, tasks, at_time):
        """Combine catalog bounds, required passbands, and sampled Doppler shifts."""
        at_time = self._normalize_time(at_time)
        calculation_cache = {}
        estimates = []

        for task in tasks:
            exact_transmitters = [
                transmitter for transmitter in task.get("transmitters", [])
                if (transmitter.get("frequency_type") or "").lower() == "exact"
            ]
            if not exact_transmitters:
                estimates.append(task)
                continue

            rise = self._normalize_time(datetime.fromisoformat(task["rise_at"]))
            end = self._normalize_time(datetime.fromisoformat(task["set_at"]))
            start = max(rise, at_time)
            if start >= end:
                estimates.append(task)
                continue

            frequencies = [float(task["low_hz"]), float(task["high_hz"])]
            norad_id = int(task["norad_id"])
            sample_times = (start, start + (end - start) / 2, end)
            for transmitter in exact_transmitters:
                try:
                    carrier = float(transmitter["low_hz"])
                except (KeyError, OverflowError, TypeError, ValueError):
                    continue
                if not isfinite(carrier) or carrier <= 0:
                    continue

                half_bandwidth = self._required_half_bandwidth(task, transmitter, carrier)
                frequencies.extend((carrier - half_bandwidth, carrier + half_bandwidth))
                for sample_time in sample_times:
                    tracked, = self.track_transmitters(
                        norad_id, [transmitter], sample_time, calculation_cache,
                    )
                    if tracked["tracking_status"] == "tracked":
                        observed = tracked["observed_frequency_hz"]
                        if isfinite(observed):
                            frequencies.extend((observed - half_bandwidth, observed + half_bandwidth))

            estimates.append({
                **task,
                "rf_low_hz": min(frequencies),
                "rf_high_hz": max(frequencies),
            })

        return estimates

    def track_tasks(self, tasks, at_time=None):
        """
        Apply transmitter tracking to a list of listening tasks.

        Doppler calculations are shared across all tasks in this plan.
        """
        at_time = self._normalize_time(at_time)
        calculation_cache = {}
        tracked_tasks = []

        for task in tasks:
            tracked_task = dict(task)

            tracked_task["transmitters"] = (
                self.track_transmitters(
                    norad_id=task["norad_id"],
                    transmitters=task.get("transmitters", []),
                    at_time=at_time,
                    calculation_cache=calculation_cache,
                )
            )

            tracked_tasks.append(tracked_task)

        return tracked_tasks
