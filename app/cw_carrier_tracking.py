"""Residual CW carrier estimation after orbital Doppler correction."""

import numpy as np
from scipy.ndimage import gaussian_filter1d

VERSION = "0.2.0"


def estimate_residual_track(times, offsets, duration):
    times = np.asarray(times, dtype=np.float64)
    offsets = np.asarray(offsets, dtype=np.float64)

    if (
        times.ndim != 1
        or times.shape != offsets.shape
        or not np.isfinite(duration)
        or duration <= 0
    ):
        return None

    valid = (
        np.isfinite(times)
        & np.isfinite(offsets)
        & (times >= 0)
        & (times <= duration)
        & (np.abs(offsets) <= 2500)
    )

    times = times[valid]
    offsets = offsets[valid]

    if len(times) < 40:
        return None

    order = np.argsort(times)
    times = times[order]
    offsets = offsets[order]

    reference_time = float(np.median(times))
    relative_times = times - reference_time

    extent = 2500 + 30 * np.max(np.abs(relative_times))
    edges = np.arange(
        -extent - 25,
        extent + 50,
        25.0,
    )

    centers = (edges[:-1] + edges[1:]) / 2

    candidates = []

    for slope in np.arange(-30.0, 30.01, 0.5):
        intercepts = offsets - slope * relative_times

        histogram, _ = np.histogram(
            intercepts,
            bins=edges,
        )

        density = gaussian_filter1d(
            histogram.astype(float),
            sigma=1.0,
        )

        peak = int(np.argmax(density))
        intercept = centers[peak]

        errors = offsets - (
            intercept + slope * relative_times
        )

        selected = np.abs(errors) <= 35

        count = int(selected.sum())

        if count < max(40, len(times) * 0.20):
            continue

        t = times[selected]

        if np.ptp(t) < 2:
            continue

        coverage = float(np.ptp(t) / duration)

        if coverage < 0.20:
            continue

        occupied = len(
            np.unique(np.floor(t / 2))
        )

        rms = float(
            np.sqrt(np.mean(errors[selected] ** 2))
        )

        candidates.append((
            count,
            occupied,
            coverage,
            -rms,
            selected,
        ))

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: item[:4],
        reverse=True,
    )

    best = None
    best_rank = None

    for candidate in candidates[:12]:
        selected = candidate[4]

        for _ in range(6):
            t = times[selected]
            f = offsets[selected]

            if len(t) < 40 or np.ptp(t) < 2:
                break

            slope, intercept = np.polyfit(t, f, 1)

            errors = offsets - (
                intercept + slope * times
            )

            updated = np.abs(errors) <= 35

            if np.array_equal(updated, selected):
                break

            selected = updated

        t = times[selected]
        f = offsets[selected]

        if len(t) < 40 or np.ptp(t) < 2:
            continue

        slope, intercept = np.polyfit(t, f, 1)

        errors = f - (intercept + slope * t)

        rms = float(np.sqrt(np.mean(errors ** 2)))
        support = len(t) / len(times)
        coverage = float(np.ptp(t) / duration)

        if (
            rms > 35
            or support < 0.20
            or coverage < 0.20
            or abs(slope) > 30
        ):
            continue

        occupied = len(
            np.unique(np.floor(t / 2))
        )

        rank = (
            len(t),
            occupied,
            coverage,
            -rms,
        )

        if best_rank is not None and rank <= best_rank:
            continue

        best_rank = rank

        best = {
            "version": VERSION,
            "offset_hz": float(intercept),
            "drift_hz_s": float(slope),
            "residual_rms_hz": rms,
            "observations": int(len(t)),
            "support": float(support),
            "coverage": coverage,
            "occupied_time_bins": int(occupied),
            "observed_start_seconds": float(t.min()),
            "observed_end_seconds": float(t.max()),
            "verified": False,
        }

    return best
